"""Walk-in sales through the API (SRS M11): pricing, several lines, discounts and their
permissions, payments, stock, missing stock (design D2), duplicate submissions, receipts,
voids, daily sales and stall isolation."""

import uuid

import pytest
import sqlalchemy as sa

from app.extensions import db
from tests.helpers import code, employee_session
from tests.inventory_helpers import fully_reconciled, ids, level
from tests.purchase_helpers import count
from tests.sales_helpers import PRICES, SALES, counter_stall, line, pay, sell
from tests.stall_helpers import admin_client

pytestmark = pytest.mark.db


@pytest.fixture
def admin(db_app, make_api):
    return admin_client(db_app, make_api)


@pytest.fixture
def products(api, db_app, admin):
    return counter_stall(api, db_app, admin)


@pytest.fixture
def owner(api, products):
    return api


def on_hand(app, product):
    return level(app, ids(app, product).product_id)["on_hand"]


def test_ac_m11_1_and_2_cleaned_mathi_sale(owner, products, db_app):
    """1.520 kg cleaned at Rs 160 + Rs 20/kg = 273.60 -> Rs 274 (+0.40); stock -1.520 kg."""
    response = sell(
        owner,
        [line(products["mathi"], 1520, preparation="CLEANED", note="Medium pieces")],
        [pay("CASH", 274, tendered="500")],
    )
    assert response.status_code == 201, response.get_json()
    sale = response.get_json()["sale"]
    item = sale["items"][0]
    assert (item["item_amount"], item["preparation_amount"], item["line_amount"]) == (
        "243.20",
        "30.40",
        "273.60",
    )
    assert item["quantity_display"] == "1.520" and item["preparation"] == "CLEANED"
    assert item["note"] == "Medium pieces"
    assert sale["rounding_amount"] == "0.40" and sale["total_amount"] == "274.00"
    assert sale["paid_amount"] == "274.00" and sale["change_given"] == "226.00"
    assert sale["payments"][0]["change"] == "226.00"
    assert sale["receipt_number"].startswith("W/") and sale["receipt_number"].endswith("/000001")
    assert sale["status"] == "COMPLETED" and sale["duplicate"] is False
    assert on_hand(db_app, products["mathi"]) == 10_000 - 1520
    assert count(db_app, "stock_movements", "movement_type = 'SALE_WALKIN'") == 1
    assert count(db_app, "payments", "walkin_sale_id IS NOT NULL") == 1
    assert fully_reconciled(db_app)


def test_several_items_split_payment_and_upi_reference(owner, products, db_app):
    response = sell(
        owner,
        [
            line(products["mathi"], 2000),  # whole: 320
            line(products["ayala"], 750),  # 225
            line(products["njandu"], 2),  # 360
            line(products["mathi"], 500, preparation="CLEANED"),  # 80 + 10
        ],
        [pay("CASH", 500), pay("UPI_DIRECT", 495, upi_utr="412345678901")],
    )
    assert response.status_code == 201, response.get_json()
    sale = response.get_json()["sale"]
    assert sale["total_amount"] == "995.00" and len(sale["items"]) == 4
    assert [i["line_no"] for i in sale["items"]] == [1, 2, 3, 4]
    assert {p["method"]: p["amount"] for p in sale["payments"]} == {
        "CASH": "500.00",
        "UPI_DIRECT": "495.00",
    }
    assert on_hand(db_app, products["mathi"]) == 7_500
    assert on_hand(db_app, products["njandu"]) == 10
    assert fully_reconciled(db_app)


def test_payments_must_match_the_total(owner, products, db_app):
    response = sell(
        owner, [line(products["mathi"], 1520, preparation="CLEANED")], [pay("CASH", 273)]
    )
    assert response.status_code == 422 and code(response) == "PAYMENT_MISMATCH"
    assert response.get_json()["error"]["details"] == {
        "total": "274.00",
        "paid": "273.00",
        "difference": "1.00",
    }
    assert count(db_app, "walkin_sales") == 0
    assert on_hand(db_app, products["mathi"]) == 10_000


def test_bargaining_needs_permission_and_is_logged(owner, products, make_api, db_app):
    """BR-M11-4, AC-M11-3."""
    seller, _ = employee_session(make_api, owner, ["walkin.sell"])
    bargained = [
        line(
            products["mathi"],
            1520,
            preparation="CLEANED",
            unit_price="150",
            override_reason="Regular customer",
        )
    ]
    denied = sell(seller, bargained, [pay("CASH", 258)])
    assert denied.status_code == 403 and code(denied) == "OVERRIDE_NOT_PERMITTED"
    response = sell(owner, bargained, [pay("UPI_DIRECT", 258)])
    assert response.status_code == 201, response.get_json()
    item = response.get_json()["sale"]["items"][0]
    assert item["list_unit_price"] == "160.00" and item["unit_price"] == "150.00"
    assert item["price_overridden"] and item["price_override_reason"] == "Regular customer"
    assert response.get_json()["sale"]["rounding_amount"] == "-0.40"
    assert count(db_app, "audit_logs", "action = 'sale.discount_given'") == 1
    # A reason is required, and the price can't go above today's price.
    no_reason = sell(owner, [line(products["mathi"], 1000, unit_price="150")], [pay("CASH", 150)])
    assert code(no_reason) == "VALIDATION_FAILED"
    above = sell(
        owner,
        [line(products["mathi"], 1000, unit_price="170", override_reason="Festival")],
        [pay("CASH", 170)],
    )
    assert code(above) == "VALIDATION_FAILED"


def test_large_discounts_are_owner_only(owner, products, make_api, db_app):
    manager, _ = employee_session(make_api, owner, ["walkin.sell", "walkin.price_override"])
    ok = sell(
        manager,
        [line(products["mathi"], 1000, unit_price="112", override_reason="Last fish of the day")],
        [pay("CASH", 112)],
    )  # 30% off: allowed
    assert ok.status_code == 201, ok.get_json()
    big = sell(
        manager,
        [line(products["mathi"], 1000, unit_price="111.99", override_reason="Too much")],
        [pay("CASH", 112)],
    )
    assert code(big) == "OVERRIDE_NOT_PERMITTED"
    assert big.get_json()["error"]["details"]["owner_only_above_pct"] == "30"
    bill = sell(
        manager,
        [line(products["ayala"], 1000)],
        [pay("CASH", 200)],
        discount_amount="100",
        discount_reason="Damaged fish",
    )  # 33% bill discount
    assert code(bill) == "OVERRIDE_NOT_PERMITTED"
    by_owner = sell(
        owner,
        [line(products["ayala"], 1000)],
        [pay("CASH", 200)],
        discount_amount="100",
        discount_reason="Damaged fish",
    )
    assert by_owner.status_code == 201, by_owner.get_json()
    sale = by_owner.get_json()["sale"]
    assert sale["discount_amount"] == "100.00" and sale["total_amount"] == "200.00"
    assert sale["discount_reason"] == "Damaged fish" and sale["discount_by"]["name"]


def test_sale_permissions(owner, products, make_api):
    viewer, _ = employee_session(make_api, owner, ["stock.view"])
    denied = sell(viewer, [line(products["mathi"], 500)], [pay("CASH", 80)])
    assert denied.status_code == 403
    assert denied.get_json()["error"]["details"]["required_permissions"] == ["walkin.sell"]
    assert viewer.get(SALES).status_code == 403


def test_unconfirmed_price_warns_and_products_not_sold_walkin(owner, products, db_app):
    owner.post(f"{PRICES}/unpublish", {"products": [products["mathi"]]})
    response = sell(owner, [line(products["mathi"], 1000)], [pay("CASH", 160)])
    assert response.status_code == 201
    assert response.get_json()["sale"]["warnings"] == [
        {"line": 0, "code": "PRICE_NOT_CONFIRMED_TODAY"}
    ]
    owner.request(
        "PATCH", f"/api/v1/stall/products/{products['ayala']}", json={"sell_walkin": False}
    )
    refused = sell(owner, [line(products["ayala"], 1000)], [pay("CASH", 300)])
    assert code(refused) == "PRODUCT_NOT_AVAILABLE"
    unknown = sell(owner, [line("01JBZ3M5Q8W4E2R6T7Y9V0A1BP", 1000)], [pay("CASH", 300)])
    assert code(unknown) == "PRODUCT_NOT_FOUND"
    walkin_only = sell(
        owner, [line(products["njandu"], 1, preparation="CLEANED")], [pay("CASH", 180)]
    )
    assert code(walkin_only) == "PREPARATION_UNAVAILABLE"


def test_short_stock_is_refused_unless_missing_stock_is_added(owner, products, db_app, make_api):
    """Design D2: stock never goes negative; the counter can add the missing fish."""
    mathi = products["mathi"]
    short = sell(owner, [line(mathi, 12_000)], [pay("CASH", 1920)])
    assert short.status_code == 422 and code(short) == "INSUFFICIENT_STOCK"
    details = short.get_json()["error"]["details"]
    assert details["can_add_missing_stock"] is True
    assert details["shortfalls"][0]["missing_qty"] == 2_000
    assert details["shortfalls"][0]["missing_display"] == "2.000"
    assert count(db_app, "walkin_sales") == 0

    response = sell(owner, [line(mathi, 12_000)], [pay("CASH", 1920)], add_missing_stock=True)
    assert response.status_code == 201, response.get_json()
    assert response.get_json()["sale"]["items"][0]["unrecorded_stock_added"] == 2_000
    assert on_hand(db_app, mathi) == 0
    assert count(db_app, "inventory_batches", "origin = 'UNRECORDED'") == 1
    assert count(db_app, "stock_movements", "movement_type = 'UNRECORDED_ARRIVAL'") == 1
    assert count(db_app, "audit_logs", "action = 'stock.unrecorded_added'") == 1
    summary = owner.get(f"{SALES}/daily-summary").get_json()
    assert summary["unrecorded_stock_added"][0]["quantity_display"] == "2.000"
    assert fully_reconciled(db_app)

    # With the stall setting off, only staff with stock.adjust may add stock.
    assert owner.put(f"{SALES}/settings", {"allow_unrecorded_stock_add": False}).status_code == 200
    seller, _ = employee_session(make_api, owner, ["walkin.sell"])
    refused = sell(seller, [line(mathi, 500)], [pay("CASH", 80)], add_missing_stock=True)
    assert code(refused) == "UNRECORDED_STOCK_NOT_PERMITTED"
    plain = sell(seller, [line(mathi, 500)], [pay("CASH", 80)])
    assert plain.get_json()["error"]["details"]["can_add_missing_stock"] is False
    assert on_hand(db_app, mathi) == 0


def test_ac_m11_4_duplicate_submission_returns_the_original(owner, products, db_app):
    txn = str(uuid.uuid4())
    body = ([line(products["njandu"], 2)], [pay("CASH", 360)])
    first = sell(owner, *body, client_txn_id=txn)
    again = sell(owner, *body, client_txn_id=txn)
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.get_json()["sale"]["id"] == first.get_json()["sale"]["id"]
    assert again.get_json()["sale"]["duplicate"] is True
    assert count(db_app, "walkin_sales") == 1
    assert on_hand(db_app, products["njandu"]) == 10
    reused = sell(owner, [line(products["njandu"], 3)], [pay("CASH", 540)], client_txn_id=txn)
    assert code(reused) == "IDEMPOTENCY_KEY_REUSED"


def test_receipt_numbers_are_sequential_and_gapless(owner, products, db_app):
    numbers = []
    for _ in range(3):
        response = sell(owner, [line(products["njandu"], 1)], [pay("CASH", 180)])
        numbers.append(response.get_json()["sale"]["receipt_number"])
        failed = sell(owner, [line(products["njandu"], 1)], [pay("CASH", 1)])  # rolled back
        assert code(failed) == "PAYMENT_MISMATCH"
    assert [n[-6:] for n in numbers] == ["000001", "000002", "000003"]
    assert len({n[:-7] for n in numbers}) == 1  # same financial year prefix


def test_ac_m11_5_void_restores_stock_and_payments(owner, products, db_app, make_api):
    response = sell(
        owner,
        [line(products["mathi"], 1520, preparation="CLEANED"), line(products["njandu"], 2)],
        [pay("CASH", 634)],
    )
    sale = response.get_json()["sale"]
    seller, _ = employee_session(make_api, owner, ["walkin.sell"])
    assert seller.post(f"{SALES}/{sale['id']}/void", {"reason": "Customer left"}).status_code == 403
    assert code(owner.post(f"{SALES}/{sale['id']}/void", {})) == "VALIDATION_FAILED"
    voided = owner.post(f"{SALES}/{sale['id']}/void", {"reason": "Customer changed mind"})
    assert voided.status_code == 200, voided.get_json()
    body = voided.get_json()["sale"]
    assert body["status"] == "VOIDED" and body["is_void"] is True
    assert body["receipt_number"] == sale["receipt_number"]  # keeps its number
    assert body["payments"][0]["status"] == "VOIDED"
    assert on_hand(db_app, products["mathi"]) == 10_000
    assert on_hand(db_app, products["njandu"]) == 12
    assert count(db_app, "stock_movements", "movement_type = 'VOID_REVERSAL'") == 2
    again = owner.post(f"{SALES}/{sale['id']}/void", {"reason": "Twice"})
    assert code(again) == "SALE_ALREADY_VOIDED"
    assert fully_reconciled(db_app)
    summary = owner.get(f"{SALES}/daily-summary").get_json()
    assert summary["sales_count"] == 0 and summary["voided"] == {"count": 1, "amount": "634.00"}


def test_void_only_on_the_same_business_day(owner, products, db_app):
    sale = sell(owner, [line(products["njandu"], 1)], [pay("CASH", 180)]).get_json()["sale"]
    with db_app.app_context():
        db.session.execute(
            sa.text(
                "UPDATE walkin_sales SET business_date = business_date - INTERVAL 1 DAY "
                "WHERE public_id = :p"
            ),
            {"p": sale["id"]},
        )
        db.session.commit()
    response = owner.post(f"{SALES}/{sale['id']}/void", {"reason": "Too late"})
    assert code(response) == "VOID_WINDOW_CLOSED"
    assert on_hand(db_app, products["njandu"]) == 11


def test_daily_sales_summary_and_list(owner, products, make_api):
    seller, _ = employee_session(make_api, owner, ["walkin.sell"])
    sell(owner, [line(products["mathi"], 1520, preparation="CLEANED")], [pay("CASH", 274)])
    sell(seller, [line(products["njandu"], 2)], [pay("UPI_DIRECT", 360)])
    sell(
        owner,
        [line(products["ayala"], 1000)],
        [pay("CASH", 100), pay("BANK", 150)],
        discount_amount="50",
        discount_reason="Bulk buyer",
    )
    summary = owner.get(f"{SALES}/daily-summary").get_json()
    assert summary["sales_count"] == 3
    assert summary["total_sales"] == "884.00"
    assert summary["discount_amount"] == "50.00" and summary["rounding_amount"] == "0.40"
    assert summary["payments_by_method"] == {
        "CASH": "374.00",
        "UPI_DIRECT": "360.00",
        "BANK": "150.00",
    }
    assert summary["cash_in_hand"] == "374.00"
    assert sorted(s["sales_count"] for s in summary["by_staff"]) == [1, 2]
    assert summary["by_product"][0]["product"]["id"] == products["njandu"]
    listed = owner.get(SALES).get_json()
    assert len(listed["sales"]) == 3 and listed["sales"][0]["payment_methods"] == ["BANK", "CASH"]
    receipt = listed["sales"][1]["receipt_number"]
    by_receipt = owner.get(f"{SALES}?receipt_number={receipt}").get_json()["sales"]
    assert [s["receipt_number"] for s in by_receipt] == [receipt]
    detail = owner.get(f"{SALES}/{by_receipt[0]['id']}").get_json()["sale"]
    assert detail["items"][0]["product"]["id"] == products["njandu"]
    assert seller.get(f"{SALES}/daily-summary").status_code == 200


def test_sales_are_stall_scoped(owner, products, db_app, admin, make_api):
    sale = sell(owner, [line(products["mathi"], 1000)], [pay("CASH", 160)]).get_json()["sale"]
    other = make_api()
    theirs = counter_stall(other, db_app, admin, n=2, catalog=products["_catalog"])
    assert code(other.get(f"{SALES}/{sale['id']}")) == "SALE_NOT_FOUND"
    assert code(other.post(f"{SALES}/{sale['id']}/void", {"reason": "Not mine"})) == (
        "SALE_NOT_FOUND"
    )
    assert other.get(SALES).get_json()["sales"] == []
    assert other.get(f"{SALES}/daily-summary").get_json()["sales_count"] == 0
    # Selling another stall's product is refused; its own receipt numbers start at 1.
    foreign = sell(other, [line(products["mathi"], 1000)], [pay("CASH", 160)])
    assert code(foreign) == "PRODUCT_NOT_FOUND"
    mine = sell(other, [line(theirs["mathi"], 1000)], [pay("CASH", 160)]).get_json()["sale"]
    assert mine["receipt_number"][-6:] == "000001"
    assert on_hand(db_app, products["mathi"]) == 9_000
