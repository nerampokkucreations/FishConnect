"""Transactions and isolation for purchases and stock.

* An incomplete or failed purchase never changes stock (all-or-nothing completion).
* The stock ledger is append-only and idempotent.
* Only the owning stall (and staff with ``purchases.manage`` / ``stock.view``) can see or
  change its suppliers, purchases and stock - at the API and in the database.
"""

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.extensions import db
from app.modules.inventory import ledger
from tests.helpers import code, customer_payload, employee_session
from tests.purchase_helpers import (
    PURCHASES,
    STOCK,
    SUPPLIERS,
    complete,
    count,
    create_purchase,
    create_supplier,
    ledger_consistent,
    on_hand,
    purchase_body,
    stall_with_products,
)
from tests.stall_helpers import admin_client

pytestmark = pytest.mark.db


@pytest.fixture
def admin(db_app, make_api):
    return admin_client(db_app, make_api)


@pytest.fixture
def products_a(api, db_app, admin):
    return stall_with_products(api, db_app, admin)


@pytest.fixture
def owner_a(api, products_a):
    return api


@pytest.fixture
def stall_b(make_api, db_app, admin, products_a):
    client = make_api()
    products = stall_with_products(client, db_app, admin, n=2, catalog=products_a["_catalog"])
    return client, products


def _two_lines(products):
    return [
        {"product": products["mathi"], "quantity": 60000, "rate": "90"},
        {"product": products["ayala"], "quantity": 44000, "rate": "200"},
    ]


def _fail_on_second_line(monkeypatch):
    original = ledger.receive_purchase_item
    calls = []

    def flaky(receipt):
        calls.append(receipt.purchase_item_id)
        if len(calls) == 2:
            raise RuntimeError("simulated crash after the first batch was written")
        return original(receipt)

    monkeypatch.setattr(ledger, "receive_purchase_item", flaky)
    return calls


def _nothing_posted(app) -> bool:
    return (
        count(app, "inventory_batches") == 0
        and count(app, "stock_movements") == 0
        and count(app, "stock_levels", "on_hand_qty <> 0") == 0
    )


# ---------------------------------------------------------------- all-or-nothing


def test_failed_completion_leaves_purchase_draft_and_stock_untouched(
    owner_a, products_a, db_app, monkeypatch
):
    purchase = create_purchase(owner_a, _two_lines(products_a))
    calls = _fail_on_second_line(monkeypatch)
    response = complete(owner_a, purchase["id"])
    assert response.status_code == 500
    assert len(calls) == 2  # the first line was posted inside the transaction ...
    assert _nothing_posted(db_app)  # ... and rolled back with everything else
    detail = owner_a.get(f"{PURCHASES}/{purchase['id']}").get_json()["purchase"]
    assert detail["status"] == "DRAFT" and detail["completed_at"] is None
    assert all(item["batch"] is None for item in detail["items"])

    monkeypatch.undo()  # the fault is gone: completing now works exactly once
    assert complete(owner_a, purchase["id"]).status_code == 200
    assert on_hand(owner_a, products_a["mathi"]) == 60000
    assert on_hand(owner_a, products_a["ayala"]) == 44000
    assert ledger_consistent(db_app)


def test_failed_create_and_complete_saves_nothing(owner_a, products_a, db_app, monkeypatch):
    _fail_on_second_line(monkeypatch)
    body = purchase_body(_two_lines(products_a), complete=True)
    assert owner_a.post(PURCHASES, body).status_code == 500
    assert count(db_app, "purchases") == 0
    assert count(db_app, "purchase_items") == 0
    assert _nothing_posted(db_app)
    monkeypatch.undo()
    retry = owner_a.post(PURCHASES, body)  # same client_txn_id: a clean retry
    assert retry.status_code == 201
    assert retry.get_json()["purchase"]["status"] == "COMPLETED"
    assert count(db_app, "inventory_batches") == 2


def test_database_error_during_completion_rolls_back(owner_a, products_a, db_app):
    purchase = create_purchase(owner_a, _two_lines(products_a))
    with db_app.app_context():  # a stale stock row from another stall makes posting fail
        db.session.execute(
            sa.text(
                "INSERT INTO stock_levels (product_id, tenant_id, stall_id, on_hand_qty) "
                "SELECT id, tenant_id, stall_id, 0 FROM products WHERE public_id = :p"
            ),
            {"p": products_a["ayala"]},
        )
        db.session.execute(sa.text("SET FOREIGN_KEY_CHECKS = 0"))
        db.session.execute(
            sa.text(
                "UPDATE stock_levels SET stall_id = 999999 WHERE product_id = "
                "(SELECT id FROM products WHERE public_id = :p)"
            ),
            {"p": products_a["ayala"]},
        )
        db.session.execute(sa.text("SET FOREIGN_KEY_CHECKS = 1"))
        db.session.commit()
    response = complete(owner_a, purchase["id"])
    assert response.status_code == 409 and code(response) == "STOCK_CONFLICT"
    assert count(db_app, "inventory_batches") == 0
    assert count(db_app, "stock_movements") == 0
    status = owner_a.get(f"{PURCHASES}/{purchase['id']}").get_json()["purchase"]["status"]
    assert status == "DRAFT"


def test_invalid_purchase_is_not_saved(owner_a, products_a, db_app):
    bad = purchase_body(
        [
            {"product": products_a["mathi"], "quantity": 1000, "rate": "90"},
            {"product": "01JBZ3M5Q8W4E2R6T7Y9V0A1BP", "quantity": 1000, "rate": "90"},
        ],
        complete=True,
    )
    assert owner_a.post(PURCHASES, bad).status_code == 404
    assert count(db_app, "purchases") == 0
    assert _nothing_posted(db_app)


# ---------------------------------------------------------------- ledger


def test_stock_ledger_is_append_only(owner_a, products_a, db_app):
    create_purchase(owner_a, _two_lines(products_a), complete=True)
    for statement in (
        "UPDATE stock_movements SET qty_delta = 1",
        "DELETE FROM stock_movements",
    ):
        with db_app.app_context():
            with pytest.raises(DBAPIError) as exc:
                db.session.execute(sa.text(statement))
            assert "append-only" in str(exc.value)
            db.session.rollback()
    assert count(db_app, "stock_movements") == 2


def test_posting_keys_prevent_double_arrivals(owner_a, products_a, db_app):
    create_purchase(owner_a, _two_lines(products_a), complete=True)
    with db_app.app_context():
        with pytest.raises(IntegrityError):
            db.session.execute(
                sa.text(
                    "INSERT INTO stock_movements (tenant_id, stall_id, product_id, batch_id, "
                    "movement_type, qty_delta, source_type, source_id, posting_key, "
                    "business_date, created_by) "
                    "SELECT tenant_id, stall_id, product_id, batch_id, movement_type, qty_delta, "
                    "source_type, source_id, posting_key, business_date, created_by "
                    "FROM stock_movements LIMIT 1"
                )
            )
        db.session.rollback()


def test_database_rejects_negative_stock_and_overdrawn_batches(owner_a, products_a, db_app):
    create_purchase(owner_a, _two_lines(products_a), complete=True)
    for statement in (
        "UPDATE stock_levels SET on_hand_qty = -1",
        "UPDATE inventory_batches SET remaining_qty = received_qty + 1",
        "UPDATE inventory_batches SET remaining_qty = -1",
    ):
        with db_app.app_context():
            with pytest.raises(DBAPIError):
                db.session.execute(sa.text(statement))
            db.session.rollback()
    assert ledger_consistent(db_app)


# ---------------------------------------------------------------- API isolation


def test_other_stall_cannot_see_or_change_purchases(owner_a, products_a, stall_b):
    owner_b, products_b = stall_b
    supplier_a = create_supplier(owner_a)
    purchase_a = create_purchase(owner_a, _two_lines(products_a), supplier=supplier_a["id"])

    for response in (
        owner_b.get(f"{PURCHASES}/{purchase_a['id']}"),
        owner_b.post(f"{PURCHASES}/{purchase_a['id']}/complete"),
        owner_b.post(f"{PURCHASES}/{purchase_a['id']}/cancel"),
        owner_b.post(f"{PURCHASES}/{purchase_a['id']}/void", {"reason": "nope"}),
    ):
        assert response.status_code == 404 and code(response) == "PURCHASE_NOT_FOUND"
    assert owner_b.get(PURCHASES).get_json()["purchases"] == []
    # B can't use A's supplier or A's products in its own purchase
    with_supplier = owner_b.post(
        PURCHASES,
        purchase_body(
            [{"product": products_b["mathi"], "quantity": 1, "rate": "1"}],
            supplier=supplier_a["id"],
        ),
    )
    assert code(with_supplier) == "SUPPLIER_NOT_FOUND"
    with_product = owner_b.post(
        PURCHASES,
        purchase_body([{"product": products_a["mathi"], "quantity": 1000, "rate": "1"}]),
    )
    assert code(with_product) == "PRODUCT_NOT_FOUND"
    for response in (
        owner_b.get(f"{SUPPLIERS}/{supplier_a['id']}"),
        owner_b.get(f"{SUPPLIERS}/{supplier_a['id']}/history"),
        owner_b.request("PATCH", f"{SUPPLIERS}/{supplier_a['id']}", json={"name": "Hacked"}),
    ):
        assert response.status_code == 404
    assert owner_b.get(SUPPLIERS).get_json()["suppliers"] == []
    # A's purchase is still an untouched draft
    detail = owner_a.get(f"{PURCHASES}/{purchase_a['id']}").get_json()["purchase"]
    assert detail["status"] == "DRAFT" and detail["supplier"]["name"] == supplier_a["name"]


def test_same_phone_supplier_in_two_stalls_is_allowed(owner_a, stall_b):
    owner_b, _ = stall_b
    a = create_supplier(owner_a)
    b = create_supplier(owner_b)  # same phone, different business
    assert a["id"] != b["id"]


def test_other_stall_cannot_read_stock(owner_a, products_a, stall_b):
    owner_b, _ = stall_b
    create_purchase(owner_a, _two_lines(products_a), complete=True)
    assert owner_b.get(f"{STOCK}/{products_a['mathi']}").status_code == 404
    board_b = owner_b.get(STOCK).get_json()["stock"]
    assert all(row["on_hand_qty"] == 0 for row in board_b)


def test_tenant_header_cannot_select_another_stall(owner_a, products_a, stall_b):
    owner_b, _ = stall_b
    foreign = {"X-Tenant-ID": owner_b.tenant_id}
    for response in (
        owner_a.get(PURCHASES, headers=foreign),
        owner_a.post(PURCHASES, purchase_body(_two_lines(products_a)), headers=foreign),
        owner_a.get(SUPPLIERS, headers=foreign),
        owner_a.get(STOCK, headers=foreign),
    ):
        assert response.status_code == 403 and code(response) == "NO_TENANT_ACCESS"


def test_employee_permissions(owner_a, products_a, make_api, db_app):
    purchase = create_purchase(owner_a, _two_lines(products_a))
    seller, _ = employee_session(make_api, owner_a, ["walkin.sell"])
    for response in (
        seller.get(PURCHASES),
        seller.get(f"{PURCHASES}/{purchase['id']}"),
        seller.post(PURCHASES, purchase_body(_two_lines(products_a))),
        seller.post(f"{PURCHASES}/{purchase['id']}/complete"),
        seller.get(STOCK),
    ):
        assert response.status_code == 403
    assert count(db_app, "inventory_batches") == 0


def test_employee_with_purchase_rights_records_purchases(owner_a, products_a, make_api, db_app):
    buyer, _ = employee_session(make_api, owner_a, ["purchases.manage", "stock.view"])
    purchase = create_purchase(buyer, _two_lines(products_a), complete=True)
    assert purchase["status"] == "COMPLETED"
    assert on_hand(buyer, products_a["mathi"]) == 60000
    assert on_hand(owner_a, products_a["mathi"]) == 60000  # the stall's stock
    with db_app.app_context():
        roles = set(
            db.session.execute(
                sa.text("SELECT actor_role FROM audit_logs WHERE entity_public_id = :p"),
                {"p": purchase["id"]},
            ).scalars()
        )
    assert roles == {"EMPLOYEE"}


def test_customers_admins_and_anonymous_users_are_refused(owner_a, products_a, make_api, admin):
    customer = make_api()
    customer.post("/api/v1/auth/register/customer", customer_payload())
    for client in (customer, admin):
        for response in (
            client.get(PURCHASES),
            client.post(PURCHASES, purchase_body(_two_lines(products_a))),
            client.get(SUPPLIERS),
            client.get(STOCK),
        ):
            assert response.status_code == 403 and code(response) == "NO_TENANT_ACCESS"
    anonymous = make_api()
    for response in (anonymous.get(PURCHASES), anonymous.get(SUPPLIERS), anonymous.get(STOCK)):
        assert response.status_code == 401


# ---------------------------------------------------------------- database isolation


@pytest.fixture
def two_completed(owner_a, products_a, stall_b, db_app):
    owner_b, products_b = stall_b
    create_purchase(owner_a, _two_lines(products_a), complete=True)
    create_purchase(owner_b, _two_lines(products_b), complete=True)
    with db_app.app_context():
        rows = db.session.execute(
            sa.text(
                "SELECT p.tenant_id, p.stall_id, p.id, pi.id, pi.product_id, b.id "
                "FROM purchases p JOIN purchase_items pi ON pi.purchase_id = p.id "
                "JOIN inventory_batches b ON b.purchase_item_id = pi.id "
                "WHERE pi.line_no = 1 ORDER BY p.id"
            )
        ).all()
    keys = ("tenant", "stall", "purchase", "item", "product", "batch")
    return dict(zip(keys, rows[0], strict=True)), dict(zip(keys, rows[1], strict=True))


@pytest.mark.parametrize(
    "statement",
    [
        # line of A's purchase pointing at B's product
        "INSERT INTO purchase_items (tenant_id, stall_id, purchase_id, product_id, line_no,"
        " quantity, rate, amount) VALUES (:ta, :sa, :pa, :prb, 9, 1000, 1, 1)",
        # line claiming stall A inside B's purchase
        "INSERT INTO purchase_items (tenant_id, stall_id, purchase_id, product_id, line_no,"
        " quantity, rate, amount) VALUES (:ta, :sa, :pb, :pra, 9, 1000, 1, 1)",
        # batch in stall A for B's product
        "INSERT INTO inventory_batches (public_id, tenant_id, stall_id, product_id, origin,"
        " arrived_at, business_date, received_qty, remaining_qty) VALUES"
        " ('01JBZ3M5Q8W4E2R6T7Y9V0A1BP', :ta, :sa, :prb, 'ADJUSTMENT', NOW(), CURDATE(), 1, 1)",
        # movement in stall A on B's batch
        "INSERT INTO stock_movements (tenant_id, stall_id, product_id, batch_id, movement_type,"
        " qty_delta, source_type, source_id, posting_key, business_date, created_by)"
        " SELECT :ta, :sa, :pra, :bb, 'ARRIVAL', 1, 'TEST', 1, 'x', CURDATE(), id"
        " FROM users LIMIT 1",
        # stock level of B's product filed under tenant A
        "UPDATE stock_levels SET tenant_id = :ta WHERE product_id = :prb",
        # purchase charge of B's purchase filed under stall A
        "INSERT INTO purchase_charges (tenant_id, stall_id, purchase_id, charge_type, amount)"
        " VALUES (:ta, :sa, :pb, 'ICE', 1)",
    ],
)
def test_database_rejects_cross_stall_rows(db_app, two_completed, statement):
    a, b = two_completed
    params = {
        "ta": a["tenant"],
        "sa": a["stall"],
        "pa": a["purchase"],
        "pb": b["purchase"],
        "pra": a["product"],
        "prb": b["product"],
        "bb": b["batch"],
    }
    with db_app.app_context():
        with pytest.raises(IntegrityError):
            db.session.execute(sa.text(statement), params)
        db.session.rollback()
