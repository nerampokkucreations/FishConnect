"""Fish purchases: lines, prices, charges, totals, dates, lifecycle, history and the stock
batches created on completion (SRS M06/M07/M08)."""

from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from app.extensions import db
from app.modules.purchasing.purchases import today_ist
from app.modules.stalls.serializers import IST
from tests.helpers import code
from tests.purchase_helpers import (
    PURCHASES,
    STOCK,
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
def products(api, db_app, admin):
    return stall_with_products(api, db_app, admin)


@pytest.fixture
def owner(api, products):
    return api


def _harbour_purchase(owner, products, **extra):
    """SRS M07 journey: Mathi 60 kg @ Rs 90, Ayala 44 kg for Rs 8,800, ice + transport."""
    return create_purchase(
        owner,
        [
            {"product": products["mathi"], "quantity": 60000, "rate": "90"},
            {
                "product": products["ayala"],
                "quantity": 44000,
                "amount": "8800",
                "quality_note": "Very fresh",
            },
        ],
        charges=[
            {"charge_type": "ICE", "amount": "300"},
            {"charge_type": "TRANSPORT", "amount": "500"},
        ],
        supplier_bill_no="NH-1042",
        **extra,
    )


# ---------------------------------------------------------------- record a purchase


def test_record_purchase_with_multiple_items_and_charges(owner, products, db_app):
    purchase = _harbour_purchase(owner, products)
    assert purchase["status"] == "DRAFT"
    assert purchase["supplier"] == {"id": None, "name": "Harbour auction", "supplier_type": None}
    assert purchase["purchase_date"] == today_ist().isoformat()
    assert purchase["supplier_bill_no"] == "NH-1042"
    assert purchase["allocation_basis"] == "WEIGHT"  # all lines weighed
    mathi, ayala = purchase["items"]
    assert (mathi["quantity"], mathi["quantity_display"], mathi["rate"], mathi["amount"]) == (
        60000,
        "60.000",
        "90.00",
        "5400.00",
    )
    assert (ayala["rate"], ayala["amount"]) == ("200.00", "8800.00")  # AC-M06-3
    assert ayala["quality_note"] == "Very fresh"
    # Rs 800 charges spread by weight: 60/104 and 44/104
    assert (mathi["allocated_charges"], ayala["allocated_charges"]) == ("461.54", "338.46")
    assert mathi["landed_unit_cost"] == "97.6923"  # (5400 + 461.54) / 60
    assert purchase["totals"] == {
        "items_amount": "14200.00",
        "charges_amount": "800.00",
        "total_amount": "15000.00",
    }
    assert [c["charge_type"] for c in purchase["charges"]] == ["ICE", "TRANSPORT"]
    # A draft never touches stock
    assert mathi["batch"] is None
    assert on_hand(owner, products["mathi"]) == 0
    assert count(db_app, "inventory_batches") == 0
    assert count(db_app, "stock_movements") == 0


def test_completing_a_purchase_creates_stock_batches(owner, products, db_app):
    purchase = _harbour_purchase(owner, products)
    response = complete(owner, purchase["id"])
    assert response.status_code == 200, response.get_json()
    done = response.get_json()["purchase"]
    assert done["status"] == "COMPLETED" and done["completed_at"]
    for item in done["items"]:
        assert item["batch"]["status"] == "OPEN"
        assert item["batch"]["received_qty"] == item["batch"]["remaining_qty"] == item["quantity"]

    # AC-M06-1: on-hand 44.000 kg, an ARRIVAL movement, and the lot shows its arrival time
    stock = owner.get(f"{STOCK}/{products['ayala']}").get_json()
    assert (stock["on_hand_qty"], stock["on_hand_display"]) == (44000, "44.000")
    assert stock["oldest_batch_arrived_at"] == done["arrived_at"]
    (batch,) = stock["batches"]
    assert batch["origin"] == "PURCHASE" and batch["arrived_at"] == done["arrived_at"]
    assert batch["unit_cost"] == "207.6923"  # (8800 + 338.46) / 44
    (movement,) = stock["movements"]
    assert (movement["type"], movement["qty_delta"], movement["source_type"]) == (
        "ARRIVAL",
        44000,
        "PURCHASE_ITEM",
    )
    assert on_hand(owner, products["mathi"]) == 60000
    assert count(db_app, "inventory_batches") == 2
    assert ledger_consistent(db_app)


def test_landed_cost_with_allocated_charges(owner, products):
    """AC-M07-1: 60 kg at Rs 90 with Rs 600 charges -> Rs 100.00/kg on the lot."""
    purchase = create_purchase(
        owner,
        [{"product": products["mathi"], "quantity": 60000, "rate": "90"}],
        charges=[{"charge_type": "OTHER", "amount": "600", "description": "Loading coolie"}],
        complete=True,
    )
    assert purchase["status"] == "COMPLETED"
    assert purchase["items"][0]["landed_unit_cost"] == "100.0000"
    assert purchase["charges"][0]["description"] == "Loading coolie"
    batch = owner.get(f"{STOCK}/{products['mathi']}").get_json()["batches"][0]
    assert batch["unit_cost"] == "100.0000"


def test_pieces_and_value_allocation(owner, products):
    purchase = create_purchase(
        owner,
        [
            {"product": products["njandu"], "quantity": 12, "rate": "150"},  # 1800
            {"product": products["mathi"], "quantity": 10000, "rate": "90"},  # 900
        ],
        charges=[{"charge_type": "TRANSPORT", "amount": "270"}],
        complete=True,
    )
    assert purchase["allocation_basis"] == "VALUE"  # a counted line can't be spread by weight
    crab, mathi = purchase["items"]
    assert (crab["stock_unit"], crab["quantity_display"], crab["rate_unit"]) == (
        "PC",
        "12",
        "PER_PIECE",
    )
    assert (crab["allocated_charges"], mathi["allocated_charges"]) == ("180.00", "90.00")
    assert crab["landed_unit_cost"] == "165.0000"  # (1800 + 180) / 12
    assert on_hand(owner, products["njandu"]) == 12

    by_weight = owner.post(
        PURCHASES,
        purchase_body(
            [{"product": products["njandu"], "quantity": 2, "rate": "150"}],
            allocation_basis="WEIGHT",
        ),
    )
    assert code(by_weight) == "VALIDATION_FAILED"
    assert "allocation_basis" in by_weight.get_json()["error"]["details"]["fields"]


def test_supplier_record_and_inactive_supplier(owner, products):
    supplier = create_supplier(owner)
    purchase = create_purchase(
        owner,
        [{"product": products["mathi"], "quantity": 1000, "rate": "90"}],
        supplier=supplier["id"],
    )
    assert purchase["supplier"] == {
        "id": supplier["id"],
        "name": "Neendakara Harbour Traders",
        "supplier_type": "AUCTIONEER",
    }
    owner.post(f"/api/v1/stall/suppliers/{supplier['id']}/deactivate")
    blocked = owner.post(
        PURCHASES,
        purchase_body(
            [{"product": products["mathi"], "quantity": 1000, "rate": "90"}],
            supplier=supplier["id"],
        ),
    )
    assert blocked.status_code == 422 and code(blocked) == "SUPPLIER_INACTIVE"


def test_amount_must_match_quantity_times_rate(owner, products, db_app):
    response = owner.post(
        PURCHASES,
        purchase_body(
            [
                {"product": products["mathi"], "quantity": 1000, "rate": "90"},
                {"product": products["ayala"], "quantity": 2000, "rate": "200", "amount": "450"},
            ]
        ),
    )
    assert response.status_code == 400 and code(response) == "AMOUNT_MISMATCH"
    details = response.get_json()["error"]["details"]
    assert "items.1.amount" in details["fields"] and details["expected_amount"] == "400.00"
    assert count(db_app, "purchases") == 0


@pytest.mark.parametrize(
    ("extra", "error"),
    [
        ({"purchase_date": (today_ist() + timedelta(days=1)).isoformat()}, "DATE_OUT_OF_RANGE"),
        ({"purchase_date": (today_ist() - timedelta(days=31)).isoformat()}, "DATE_OUT_OF_RANGE"),
        (
            {"arrived_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat()},
            "ARRIVAL_TIME_INVALID",
        ),
        (
            {
                "purchase_date": (today_ist() - timedelta(days=2)).isoformat(),
                "arrived_at": datetime.now(IST).replace(microsecond=0).isoformat(),
            },
            "ARRIVAL_TIME_INVALID",  # not on the purchase date
        ),
    ],
)
def test_purchase_dates_are_validated(owner, products, extra, error):
    response = owner.post(
        PURCHASES,
        purchase_body([{"product": products["mathi"], "quantity": 1000, "rate": "90"}], **extra),
    )
    assert code(response) == error, response.get_json()


def test_backdated_purchase_keeps_its_date(owner, products):
    day = today_ist() - timedelta(days=3)
    arrival = datetime(day.year, day.month, day.day, 5, 45, tzinfo=IST)
    purchase = create_purchase(
        owner,
        [{"product": products["mathi"], "quantity": 5000, "rate": "90"}],
        purchase_date=day.isoformat(),
        arrived_at=arrival.isoformat(),
        complete=True,
    )
    assert purchase["purchase_date"] == day.isoformat()
    assert purchase["arrived_at"] == arrival.astimezone(UTC).replace(tzinfo=None).isoformat() + "Z"
    batch = owner.get(f"{STOCK}/{products['mathi']}").get_json()["batches"][0]
    assert batch["business_date"] == day.isoformat()


def test_inactive_product_can_be_received_with_a_warning(owner, products):
    owner.post(f"/api/v1/stall/products/{products['ayala']}/deactivate")
    purchase = create_purchase(
        owner, [{"product": products["ayala"], "quantity": 1000, "rate": "200"}]
    )
    assert purchase["warnings"] == [{"code": "PRODUCT_INACTIVE", "product": products["ayala"]}]
    detail = owner.get(f"/api/v1/stall/products/{products['ayala']}").get_json()["product"]
    assert detail["is_active"] is False  # BR-M06-5: not auto-activated


def test_unknown_product_is_rejected(owner, products):
    response = owner.post(
        PURCHASES,
        purchase_body([{"product": "01JBZ3M5Q8W4E2R6T7Y9V0A1BP", "quantity": 1000, "rate": "1"}]),
    )
    assert response.status_code == 404 and code(response) == "PRODUCT_NOT_FOUND"
    assert "items.0.product" in response.get_json()["error"]["details"]["fields"]


# ---------------------------------------------------------------- idempotency and lifecycle


def test_retrying_a_create_returns_the_same_purchase(owner, products, db_app):
    body = purchase_body(
        [{"product": products["mathi"], "quantity": 1000, "rate": "90"}], complete=True
    )
    first = owner.post(PURCHASES, body)
    again = owner.post(PURCHASES, body)
    assert first.status_code == 201 and again.status_code == 200
    assert first.get_json()["purchase"]["id"] == again.get_json()["purchase"]["id"]
    assert count(db_app, "purchases") == 1
    assert on_hand(owner, products["mathi"]) == 1000  # stock added once


def test_completing_twice_adds_stock_once(owner, products, db_app):
    purchase = _harbour_purchase(owner, products)
    assert complete(owner, purchase["id"]).status_code == 200
    again = complete(owner, purchase["id"])
    assert again.status_code == 200 and again.get_json()["purchase"]["status"] == "COMPLETED"
    assert on_hand(owner, products["mathi"]) == 60000
    assert count(db_app, "stock_movements") == 2


def test_edit_draft_then_lock_after_completion(owner, products):
    purchase = _harbour_purchase(owner, products)
    replacement = purchase_body(
        [{"product": products["njandu"], "quantity": 20, "rate": "120"}],
        supplier_name="Vypin crab farm",
        note="Live crabs",
    )
    replacement.pop("client_txn_id")
    replacement["source_type"] = "FARM"
    edited = owner.put(f"{PURCHASES}/{purchase['id']}", replacement)
    assert edited.status_code == 200, edited.get_json()
    body = edited.get_json()["purchase"]
    assert [i["quantity"] for i in body["items"]] == [20]
    assert body["charges"] == [] and body["totals"]["total_amount"] == "2400.00"
    assert body["supplier"]["name"] == "Vypin crab farm" and body["note"] == "Live crabs"

    assert complete(owner, purchase["id"]).status_code == 200
    locked = owner.put(f"{PURCHASES}/{purchase['id']}", replacement)
    assert locked.status_code == 409 and code(locked) == "PURCHASE_NOT_EDITABLE"
    assert code(owner.post(f"{PURCHASES}/{purchase['id']}/cancel")) == "PURCHASE_NOT_EDITABLE"


def test_cancel_a_draft(owner, products, db_app):
    purchase = _harbour_purchase(owner, products)
    cancelled = owner.post(f"{PURCHASES}/{purchase['id']}/cancel")
    assert cancelled.get_json()["purchase"]["status"] == "CANCELLED"
    assert code(complete(owner, purchase["id"])) == "PURCHASE_NOT_EDITABLE"
    assert count(db_app, "inventory_batches") == 0
    void = owner.post(f"{PURCHASES}/{purchase['id']}/void", {"reason": "Wrong"})
    assert code(void) == "PURCHASE_NOT_EDITABLE"


def test_void_reverses_unused_stock(owner, products, db_app):
    purchase = _harbour_purchase(owner, products, complete=True)
    response = owner.post(f"{PURCHASES}/{purchase['id']}/void", {"reason": "Entered twice"})
    assert response.status_code == 200, response.get_json()
    voided = response.get_json()["purchase"]
    assert voided["status"] == "VOID" and voided["void_reason"] == "Entered twice"
    assert all(i["batch"]["status"] == "VOID" for i in voided["items"])
    assert on_hand(owner, products["mathi"]) == 0
    stock = owner.get(f"{STOCK}/{products['mathi']}").get_json()
    assert stock["batches"] == [] and stock["oldest_batch_arrived_at"] is None
    assert [m["type"] for m in stock["movements"]] == ["PURCHASE_VOID", "ARRIVAL"]
    assert stock["movements"][0]["qty_delta"] == -60000
    assert ledger_consistent(db_app)
    # voiding again changes nothing
    assert owner.post(f"{PURCHASES}/{purchase['id']}/void", {"reason": "again"}).status_code == 200
    assert count(db_app, "stock_movements") == 4


def test_void_is_blocked_once_stock_was_used(owner, products, db_app):
    """BR-M07-3 / AC-M07-3: once a lot is consumed the purchase is locked."""
    purchase = _harbour_purchase(owner, products, complete=True)
    with db_app.app_context():  # simulate a sale from the Mathi lot
        db.session.execute(
            sa.text(
                "UPDATE inventory_batches SET remaining_qty = remaining_qty - 2000 "
                "WHERE product_id = (SELECT id FROM products WHERE public_id = :p)"
            ),
            {"p": products["mathi"]},
        )
        db.session.commit()
    response = owner.post(f"{PURCHASES}/{purchase['id']}/void", {"reason": "Mistake"})
    assert response.status_code == 409 and code(response) == "PURCHASE_LOCKED"
    assert owner.get(f"{PURCHASES}/{purchase['id']}").get_json()["purchase"]["status"] == (
        "COMPLETED"
    )
    assert count(db_app, "stock_movements", "movement_type = 'PURCHASE_VOID'") == 0


def test_product_unit_cannot_change_once_stock_exists(owner, products):
    create_purchase(
        owner, [{"product": products["mathi"], "quantity": 1000, "rate": "90"}], complete=True
    )
    response = owner.request(
        "PATCH", f"/api/v1/stall/products/{products['mathi']}", json={"sale_unit": "PIECE_FIXED"}
    )
    assert response.status_code == 422 and code(response) == "PRODUCT_LOCKED_FIELD"
    # A change within the same stock unit (grams) is still allowed
    same_unit = owner.request(
        "PATCH",
        f"/api/v1/stall/products/{products['mathi']}",
        json={"sale_unit": "PIECE_WEIGHED", "approx_piece_weight_kg": "0.080"},
    )
    assert same_unit.status_code == 200, same_unit.get_json()


# ---------------------------------------------------------------- history


def test_purchase_history_filters(owner, products):
    supplier = create_supplier(owner)
    old_day = today_ist() - timedelta(days=5)
    old = create_purchase(
        owner,
        [{"product": products["mathi"], "quantity": 1000, "rate": "90"}],
        purchase_date=old_day.isoformat(),
        complete=True,
    )
    crab = create_purchase(
        owner,
        [{"product": products["njandu"], "quantity": 5, "rate": "150"}],
        supplier=supplier["id"],
        complete=True,
    )
    draft = create_purchase(
        owner, [{"product": products["ayala"], "quantity": 1000, "rate": "200"}]
    )

    def ids(**params):
        query = "&".join(f"{k}={v}" for k, v in params.items())
        response = owner.get(f"{PURCHASES}?{query}")
        assert response.status_code == 200, response.get_json()
        return [p["id"] for p in response.get_json()["purchases"]]

    assert ids() == [draft["id"], crab["id"], old["id"]]  # newest first
    assert ids(status="COMPLETED") == [crab["id"], old["id"]]
    assert ids(status="DRAFT") == [draft["id"]]
    assert ids(supplier=supplier["id"]) == [crab["id"]]
    assert ids(product=products["mathi"]) == [old["id"]]
    assert ids(date_to=old_day.isoformat()) == [old["id"]]
    assert ids(date_from=today_ist().isoformat()) == [draft["id"], crab["id"]]
    listing = owner.get(f"{PURCHASES}?limit=2").get_json()
    assert listing["has_more"] is True and listing["purchases"][0]["item_count"] == 1
    bad = owner.get(f"{PURCHASES}?date_from=2026-02-02&date_to=2026-01-01")
    assert code(bad) == "VALIDATION_FAILED"


def test_stock_board_lists_products(owner, products):
    create_purchase(
        owner, [{"product": products["ayala"], "quantity": 2500, "rate": "200"}], complete=True
    )
    board = owner.get(STOCK).get_json()["stock"]
    by_name = {row["product"]["display_name"]["en"]: row for row in board}
    assert by_name["Ayala — Medium"]["on_hand_display"] == "2.500"
    assert by_name["Mathi"]["on_hand_qty"] == 0
    in_stock = owner.get(f"{STOCK}?in_stock=true").get_json()["stock"]
    assert [r["product"]["id"] for r in in_stock] == [products["ayala"]]
    empty = owner.get(f"{STOCK}?in_stock=false").get_json()["stock"]
    assert products["ayala"] not in [r["product"]["id"] for r in empty]
