"""Stock board, adjustments, wastage/damage, ledger history, batches, daily summary,
alerts and stock settings through the API (SRS M08)."""

import uuid
from datetime import timedelta

import pytest
import sqlalchemy as sa

from app.extensions import db
from app.modules.inventory import ledger, reservations
from app.modules.inventory.common import today_ist
from tests.helpers import code, employee_session
from tests.inventory_helpers import (
    ADJUSTMENTS,
    ALERTS,
    BATCHES,
    MOVEMENTS,
    RESERVATIONS,
    SUMMARY,
    WASTAGE,
    adjust,
    fully_reconciled,
    ids,
    receive,
    stock_of,
    waste,
)
from tests.purchase_helpers import STOCK, count, stall_with_products
from tests.stall_helpers import admin_client

pytestmark = pytest.mark.db
PRODUCTS = "/api/v1/stall/products"


@pytest.fixture
def admin(db_app, make_api):
    return admin_client(db_app, make_api)


@pytest.fixture
def products(api, db_app, admin):
    return stall_with_products(api, db_app, admin)


@pytest.fixture
def owner(api, products):
    return api


@pytest.fixture
def stocked(owner, products):
    """Mathi 10 kg @ Rs 100/kg, Ayala 5 kg @ Rs 200/kg, Njandu 12 pieces @ Rs 45."""
    purchase = receive(
        owner,
        [
            (products["mathi"], 10_000, "100"),
            (products["ayala"], 5_000, "200"),
            (products["njandu"], 12, "45"),
        ],
    )
    return {**products, "purchase": purchase}


def _movements(owner, **params):
    query = "&".join(f"{k}={v}" for k, v in params.items())
    response = owner.get(f"{MOVEMENTS}?{query}")
    assert response.status_code == 200, response.get_json()
    return response.get_json()


# ---------------------------------------------------------------- stock board


def test_stock_board_shows_every_figure_and_status(owner, stocked, db_app):
    assert (
        owner.request(
            "PATCH", f"{PRODUCTS}/{stocked['mathi']}", json={"low_stock_threshold_qty": "12"}
        ).status_code
        == 200
    )
    board = owner.get(STOCK).get_json()["stock"]
    rows = {row["product"]["id"]: row for row in board}
    mathi = rows[stocked["mathi"]]
    assert (mathi["on_hand_qty"], mathi["on_hand_display"]) == (10_000, "10.000")
    assert mathi["stock_unit"] == "G" and mathi["reserved_qty"] == 0
    assert mathi["online_available_qty"] == 10_000
    assert (mathi["low_stock_limit_qty"], mathi["status"]) == (12_000, "LOW_STOCK")
    njandu = rows[stocked["njandu"]]
    assert (njandu["on_hand_display"], njandu["stock_unit"], njandu["status"]) == (
        "12",
        "PC",
        "IN_STOCK",
    )
    assert mathi["oldest_batch_arrived_at"] is not None

    low = owner.get(f"{STOCK}?status=LOW_STOCK").get_json()["stock"]
    assert [row["product"]["id"] for row in low] == [stocked["mathi"]]
    waste(owner, stocked["ayala"], 5_000)
    out = owner.get(f"{STOCK}?status=OUT_OF_STOCK").get_json()["stock"]
    assert [row["product"]["id"] for row in out] == [stocked["ayala"]]
    assert owner.get(f"{STOCK}?status=EMPTY").status_code == 400


def test_product_stock_detail_lists_open_batches_fifo(owner, stocked):
    receive(owner, [(stocked["mathi"], 4_000, "120")])
    detail = stock_of(owner, stocked["mathi"])
    assert detail["on_hand_qty"] == 14_000
    assert [b["remaining_qty"] for b in detail["batches"]] == [10_000, 4_000]
    assert [b["unit_cost"] for b in detail["batches"]] == ["100.0000", "120.0000"]
    assert {m["type"] for m in detail["movements"]} == {"ARRIVAL"}


# ---------------------------------------------------------------- adjustments


def test_adjustment_in_adds_a_batch_with_cost(owner, stocked, db_app):
    response = adjust(
        owner, stocked["mathi"], "IN", 2_000, "FOUND_STOCK", unit_cost="80", note="In ice box"
    )
    assert response.status_code == 201, response.get_json()
    adjustment = response.get_json()["adjustment"]
    assert adjustment["direction"] == "IN" and adjustment["quantity_display"] == "2.000"
    assert (adjustment["unit_cost"], adjustment["cost_value"]) == ("80.0000", "160.00")
    assert adjustment["stock"]["on_hand_qty"] == 12_000
    assert adjustment["created_by"]["name"]
    origins = [b["origin"] for b in stock_of(owner, stocked["mathi"])["batches"]]
    assert origins == ["PURCHASE", "ADJUSTMENT"]
    moves = _movements(owner, product=stocked["mathi"], movement_type="ADJUSTMENT_PLUS")
    assert [m["qty_delta"] for m in moves["movements"]] == [2_000]
    assert moves["movements"][0]["source"] == {"type": "ADJUSTMENT", "id": adjustment["id"]}
    assert count(db_app, "audit_logs", "action = 'stock.adjusted'") == 1
    assert fully_reconciled(db_app)


def test_adjustment_out_is_fifo_and_refused_below_zero(owner, stocked, db_app):
    receive(owner, [(stocked["mathi"], 4_000, "120")])  # second, newer batch
    response = adjust(owner, stocked["mathi"], "OUT", 11_000, "DATA_ENTRY_ERROR")
    assert response.status_code == 201, response.get_json()
    # FIFO: all 10 kg of the old batch @100 + 1 kg of the new one @120
    assert response.get_json()["adjustment"]["cost_value"] == "1120.00"
    batches = owner.get(f"{BATCHES}?product={stocked['mathi']}&status=all").get_json()["batches"]
    assert [(b["status"], b["remaining_qty"]) for b in batches] == [
        ("DEPLETED", 0),
        ("OPEN", 3_000),
    ]

    before = (count(db_app, "stock_movements"), count(db_app, "stock_adjustments"))
    refused = adjust(owner, stocked["mathi"], "OUT", 3_001)
    assert refused.status_code == 422 and code(refused) == "INSUFFICIENT_STOCK"
    details = refused.get_json()["error"]["details"]
    assert (details["available_qty"], details["available_display"]) == (3_000, "3.000")
    assert (count(db_app, "stock_movements"), count(db_app, "stock_adjustments")) == before
    assert stock_of(owner, stocked["mathi"])["on_hand_qty"] == 3_000
    assert adjust(owner, stocked["mathi"], "OUT", 3_000).status_code == 201
    assert stock_of(owner, stocked["mathi"])["on_hand_qty"] == 0
    assert code(adjust(owner, stocked["mathi"], "OUT", 1)) == "INSUFFICIENT_STOCK"
    assert fully_reconciled(db_app)


def test_adjustment_on_a_product_never_stocked(owner, products):
    refused = adjust(owner, products["mathi"], "OUT", 500)
    assert code(refused) == "INSUFFICIENT_STOCK"
    assert refused.get_json()["error"]["details"]["available_qty"] == 0
    added = adjust(owner, products["mathi"], "IN", 500, "FOUND_STOCK")
    assert added.status_code == 201
    assert added.get_json()["adjustment"]["cost_value"] is None  # cost unknown


def test_adjustment_is_idempotent(owner, stocked, db_app):
    body = {
        "client_txn_id": str(uuid.uuid4()),
        "product": stocked["mathi"],
        "direction": "OUT",
        "quantity": 1_000,
        "reason_code": "COUNT_CORRECTION",
    }
    first = owner.post(ADJUSTMENTS, body)
    again = owner.post(ADJUSTMENTS, body)
    assert (first.status_code, again.status_code) == (201, 200)
    assert first.get_json()["adjustment"]["id"] == again.get_json()["adjustment"]["id"]
    assert stock_of(owner, stocked["mathi"])["on_hand_qty"] == 9_000  # deducted once
    assert count(db_app, "stock_adjustments") == 1
    reused = owner.post(ADJUSTMENTS, {**body, "quantity": 2_000})
    assert reused.status_code == 422 and code(reused) == "IDEMPOTENCY_KEY_REUSED"


def test_adjustment_list_and_detail(owner, stocked):
    a = adjust(owner, stocked["mathi"], "IN", 500, "FOUND_STOCK").get_json()["adjustment"]
    adjust(owner, stocked["ayala"], "OUT", 200, "COUNT_CORRECTION")
    adjust(owner, stocked["mathi"], "OUT", 100, "OTHER", note="Sample for inspector")
    listed = owner.get(ADJUSTMENTS).get_json()["adjustments"]
    assert [x["direction"] for x in listed] == ["OUT", "OUT", "IN"]  # newest first
    only_in = owner.get(f"{ADJUSTMENTS}?direction=IN").get_json()["adjustments"]
    assert [x["id"] for x in only_in] == [a["id"]]
    mathi = owner.get(f"{ADJUSTMENTS}?product={stocked['mathi']}").get_json()["adjustments"]
    assert len(mathi) == 2 and mathi[0]["note"] == "Sample for inspector"
    by_reason = owner.get(f"{ADJUSTMENTS}?reason_code=OTHER").get_json()["adjustments"]
    assert len(by_reason) == 1
    assert owner.get(f"{ADJUSTMENTS}/{a['id']}").get_json()["adjustment"]["quantity"] == 500
    missing = owner.get(f"{ADJUSTMENTS}/01JBZ3M5Q8W4E2R6T7Y9V0A1BP")
    assert code(missing) == "ADJUSTMENT_NOT_FOUND"


def test_adjustment_validation(owner, stocked):
    for overrides, field in [
        ({"quantity": "1.5"}, "quantity"),
        ({"quantity": 0}, "quantity"),
        ({"direction": "OUT", "reason_code": "FOUND_STOCK"}, "reason_code"),
        ({"reason_code": "OTHER"}, "note"),
        ({"stall_id": 1}, "stall_id"),
    ]:
        body = {
            "client_txn_id": str(uuid.uuid4()),
            "product": stocked["mathi"],
            "direction": "IN",
            "quantity": 500,
            "reason_code": "FOUND_STOCK",
            **overrides,
        }
        response = owner.post(ADJUSTMENTS, body)
        assert code(response) == "VALIDATION_FAILED", overrides
        assert field in response.get_json()["error"]["details"]["fields"]
    unknown = adjust(owner, "01JBZ3M5Q8W4E2R6T7Y9V0A1BP", "IN", 500, "FOUND_STOCK")
    assert unknown.status_code == 404 and code(unknown) == "PRODUCT_NOT_FOUND"


# ---------------------------------------------------------------- wastage and damage


def test_wastage_and_damage_are_tracked_separately(owner, stocked, db_app):
    wasted = waste(owner, stocked["mathi"], 1_500, "SPOILED", note="Ice ran out")
    assert wasted.status_code == 201, wasted.get_json()
    entry = wasted.get_json()["entry"]
    assert (entry["loss_type"], entry["quantity_display"], entry["cost_value"]) == (
        "WASTAGE",
        "1.500",
        "150.00",
    )
    assert entry["stock"]["on_hand_qty"] == 8_500
    damaged = waste(owner, stocked["njandu"], 2, "DAMAGED_IN_TRANSIT", loss_type="DAMAGE")
    assert damaged.status_code == 201, damaged.get_json()
    assert damaged.get_json()["entry"]["cost_value"] == "90.00"
    assert stock_of(owner, stocked["njandu"])["on_hand_qty"] == 10

    types = [m["type"] for m in _movements(owner)["movements"][:2]]
    assert types == ["DAMAGE", "WASTAGE"]
    only_damage = owner.get(f"{WASTAGE}?loss_type=DAMAGE").get_json()["entries"]
    assert [e["reason_code"] for e in only_damage] == ["DAMAGED_IN_TRANSIT"]
    assert len(owner.get(WASTAGE).get_json()["entries"]) == 2
    got = owner.get(f"{WASTAGE}/{entry['id']}").get_json()["entry"]
    assert got["note"] == "Ice ran out"
    assert code(waste(owner, stocked["mathi"], 9_000)) == "INSUFFICIENT_STOCK"
    assert code(waste(owner, stocked["mathi"], 100, "SPOILED", loss_type="DAMAGE")) == (
        "VALIDATION_FAILED"
    )
    assert count(db_app, "audit_logs", "action = 'stock.damage_recorded'") == 1
    assert fully_reconciled(db_app)


def test_wastage_is_idempotent(owner, stocked):
    body = {
        "client_txn_id": str(uuid.uuid4()),
        "product": stocked["ayala"],
        "quantity": 700,
        "reason_code": "UNSOLD_DISCARDED",
    }
    assert owner.post(WASTAGE, body).status_code == 201
    assert owner.post(WASTAGE, body).status_code == 200
    assert stock_of(owner, stocked["ayala"])["on_hand_qty"] == 4_300
    assert code(owner.post(WASTAGE, {**body, "reason_code": "SPOILED"})) == (
        "IDEMPOTENCY_KEY_REUSED"
    )


# ---------------------------------------------------------------- history and batches


def test_movement_history_traces_every_change(owner, stocked, db_app):
    adj = adjust(owner, stocked["mathi"], "OUT", 250).get_json()["adjustment"]
    loss = waste(owner, stocked["mathi"], 750).get_json()["entry"]
    moves = _movements(owner, product=stocked["mathi"])["movements"]
    assert [(m["type"], m["qty_delta"], m["qty_display"]) for m in moves] == [
        ("WASTAGE", -750, "-0.750"),
        ("ADJUSTMENT_MINUS", -250, "-0.250"),
        ("ARRIVAL", 10_000, "10.000"),
    ]
    assert [m["source"] for m in moves] == [
        {"type": "WASTAGE", "id": loss["id"]},
        {"type": "ADJUSTMENT", "id": adj["id"]},
        {"type": "PURCHASE", "id": stocked["purchase"]["id"]},
    ]
    assert all(m["batch"] and m["created_by"]["name"] for m in moves)
    assert moves[0]["unit_cost"] == "100.0000" and moves[0]["is_reversal"] is False

    page = _movements(owner, limit=2)
    assert len(page["movements"]) == 2 and page["has_more"] is True
    today = today_ist()
    assert len(_movements(owner, date_from=today.isoformat())["movements"]) == 5
    tomorrow = (today + timedelta(days=1)).isoformat()
    assert _movements(owner, date_from=tomorrow)["movements"] == []
    batch_id = moves[0]["batch"]
    assert len(_movements(owner, batch=batch_id)["movements"]) == 3
    bad = owner.get(f"{MOVEMENTS}?date_from={tomorrow}&date_to={today.isoformat()}")
    assert code(bad) == "VALIDATION_FAILED"
    assert code(owner.get(f"{MOVEMENTS}?batch=01JBZ3M5Q8W4E2R6T7Y9V0A1BP")) == "BATCH_NOT_FOUND"


def test_batches_list_and_detail(owner, stocked):
    waste(owner, stocked["ayala"], 5_000)
    open_batches = owner.get(BATCHES).get_json()["batches"]
    assert {b["product"]["id"] for b in open_batches} == {stocked["mathi"], stocked["njandu"]}
    depleted = owner.get(f"{BATCHES}?status=depleted").get_json()["batches"]
    assert [(b["used_qty"], b["remaining_qty"]) for b in depleted] == [(5_000, 0)]
    assert depleted[0]["purchase"] == stocked["purchase"]["id"]
    assert depleted[0]["age_days"] == 0
    mathi = owner.get(f"{BATCHES}?product={stocked['mathi']}").get_json()["batches"][0]
    assert mathi["remaining_value"] == "1000.00"
    detail = owner.get(f"{BATCHES}/{depleted[0]['id']}").get_json()["batch"]
    assert [m["type"] for m in detail["movements"]] == ["ARRIVAL", "WASTAGE"]
    assert code(owner.get(f"{BATCHES}/01JBZ3M5Q8W4E2R6T7Y9V0A1BP")) == "BATCH_NOT_FOUND"


# ---------------------------------------------------------------- daily summary


def _sell(db_app, product_public_id, qty, source_id, movement_type="SALE_WALKIN"):
    """Stand-in for the walk-in sales module (M11): a FIFO sale posting."""
    who = ids(db_app, product_public_id)
    with db_app.app_context():
        ledger.issue(
            who.posting(),
            qty,
            movement_type=movement_type,
            source_type="WALKIN_ITEM",
            source_id=source_id,
            key_prefix=f"WI:{source_id}:SALE",
        )
        db.session.commit()


def test_daily_summary_opening_to_closing(owner, stocked, db_app):
    yesterday = today_ist() - timedelta(days=1)
    receive(owner, [(stocked["mathi"], 3_000, "90")], purchase_date=yesterday.isoformat())
    # today: purchased 10 kg (fixture), +1 kg found, -0.5 kg count, -1.2 kg wastage,
    # -0.3 kg damage, 2 kg walk-in, 1.06 kg online
    adjust(owner, stocked["mathi"], "IN", 1_000, "FOUND_STOCK")
    adjust(owner, stocked["mathi"], "OUT", 500)
    waste(owner, stocked["mathi"], 1_200)
    waste(owner, stocked["mathi"], 300, "DAMAGED_HANDLING", loss_type="DAMAGE")
    _sell(db_app, stocked["mathi"], 2_000, source_id=1)
    who = ids(db_app, stocked["mathi"])
    with db_app.app_context():
        reservations.reserve(
            tenant_id=who.tenant_id,
            stall_id=who.stall_id,
            product_id=who.product_id,
            source_id=77,
            qty=1_000,
        )
        reservations.consume(
            stall_id=who.stall_id,
            source_id=77,
            actual_qty=1_060,
            actor_id=who.actor_id,
            business_date=today_ist(),
        )
        db.session.commit()

    summary = owner.get(SUMMARY).get_json()
    assert summary["is_today"] is True
    rows = {r["product"]["id"]: r for r in summary["products"]}
    q = rows[stocked["mathi"]]["quantities"]
    assert q == {
        "opening": 3_000,
        "purchased": 10_000,
        "purchase_voided": 0,
        "sold_walkin": 2_000,
        "sold_online": 1_060,
        "returned": 0,
        "wastage": 1_200,
        "damaged": 300,
        "adjusted_in": 1_000,
        "adjusted_out": 500,
        "transferred": 0,
        "closing": 8_940,
    }
    assert rows[stocked["mathi"]]["display"]["closing"] == "8.940"
    assert stock_of(owner, stocked["mathi"])["on_hand_qty"] == 8_940
    # wastage 1.2 kg + damage 0.3 kg, FIFO from yesterday's batch @90
    assert rows[stocked["mathi"]]["loss_value"] == "135.00"
    assert summary["totals"]["G"]["quantities"]["purchased"] == 15_000
    assert summary["totals"]["PC"]["quantities"]["closing"] == 12

    past = owner.get(f"{SUMMARY}?date={yesterday.isoformat()}").get_json()
    assert past["is_today"] is False
    assert [r["quantities"]["closing"] for r in past["products"]] == [3_000]
    only = owner.get(f"{SUMMARY}?product={stocked['njandu']}").get_json()["products"]
    assert [r["product"]["id"] for r in only] == [stocked["njandu"]]
    future = (today_ist() + timedelta(days=1)).isoformat()
    assert code(owner.get(f"{SUMMARY}?date={future}")) == "VALIDATION_FAILED"
    assert fully_reconciled(db_app)


# ---------------------------------------------------------------- alerts and settings


def test_low_stock_out_of_stock_and_over_reserved_alerts(owner, stocked, db_app):
    owner.request("PATCH", f"{PRODUCTS}/{stocked['mathi']}", json={"low_stock_threshold_qty": "12"})
    who = ids(db_app, stocked["ayala"])
    with db_app.app_context():
        reservations.reserve(
            tenant_id=who.tenant_id,
            stall_id=who.stall_id,
            product_id=who.product_id,
            source_id=5,
            qty=3_000,
        )
        db.session.commit()
    waste(owner, stocked["ayala"], 4_000)  # walk-in reality: stock left, 1 kg < 3 kg held
    waste(owner, stocked["njandu"], 12)
    body = owner.get(ALERTS).get_json()
    assert [(a["type"], a["severity"]) for a in body["alerts"]] == [
        ("OVER_RESERVED", "critical"),
        ("OUT_OF_STOCK", "warning"),
        ("LOW_STOCK", "info"),
    ]
    assert [a["product"]["id"] for a in body["alerts"]] == [
        stocked["ayala"],
        stocked["njandu"],
        stocked["mathi"],
    ]
    assert body["counts"] == {"OVER_RESERVED": 1, "OUT_OF_STOCK": 1, "LOW_STOCK": 1}
    # The response of a posting carries the same warning
    response = waste(owner, stocked["ayala"], 100)
    assert response.get_json()["entry"]["warnings"][0]["code"] == "OVER_RESERVED"
    # Inactive products don't raise alerts
    owner.post(f"{PRODUCTS}/{stocked['njandu']}/deactivate")
    types = [a["type"] for a in owner.get(ALERTS).get_json()["alerts"]]
    assert "OUT_OF_STOCK" not in types


def test_online_buffer_and_sold_out_switch(owner, stocked, db_app):
    url = f"{STOCK}/{stocked['mathi']}/settings"
    response = owner.request("PATCH", url, json={"online_buffer_qty": 1_000})
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["stock"]["online_available_qty"] == 9_000
    sold_out = owner.request("PATCH", url, json={"is_sold_out_online": True}).get_json()["stock"]
    assert (sold_out["is_sold_out_online"], sold_out["online_available_qty"]) == (True, 0)
    assert sold_out["on_hand_qty"] == 10_000  # walk-in unaffected
    # The next arrival clears the switch (BR-M08-4)
    receive(owner, [(stocked["mathi"], 1_000, "100")])
    assert stock_of(owner, stocked["mathi"])["is_sold_out_online"] is False
    for body in ({}, {"online_buffer_qty": -1}, {"on_hand_qty": 50_000}):
        assert code(owner.request("PATCH", url, json=body)) == "VALIDATION_FAILED", body
    assert count(db_app, "audit_logs", "action = 'stock.settings_updated'") == 2


def test_reservations_are_listed_for_staff(owner, stocked, db_app):
    who = ids(db_app, stocked["mathi"])
    with db_app.app_context():
        for source_id in (1, 2):
            reservations.reserve(
                tenant_id=who.tenant_id,
                stall_id=who.stall_id,
                product_id=who.product_id,
                source_id=source_id,
                qty=1_000,
            )
        reservations.release(stall_id=who.stall_id, source_id=2, reason="CANCELLED")
        db.session.commit()
    active = owner.get(RESERVATIONS).get_json()["reservations"]
    assert [(r["qty_display"], r["status"]) for r in active] == [("1.000", "ACTIVE")]
    every = owner.get(f"{RESERVATIONS}?status=ALL").get_json()["reservations"]
    assert [r["close_reason"] for r in every] == ["CANCELLED", None]
    assert stock_of(owner, stocked["mathi"])["reserved_qty"] == 1_000


# ---------------------------------------------------------------- permissions and isolation


def test_employee_permissions(owner, stocked, make_api):
    viewer, _ = employee_session(make_api, owner, ["stock.view"])
    assert viewer.get(STOCK).status_code == 200
    assert viewer.get(ALERTS).status_code == 200
    assert viewer.get(SUMMARY).status_code == 200
    denied = adjust(viewer, stocked["mathi"], "OUT", 100)
    assert denied.status_code == 403
    assert denied.get_json()["error"]["details"]["required_permissions"] == ["stock.adjust"]
    assert waste(viewer, stocked["mathi"], 100).status_code == 403
    settings = viewer.request(
        "PATCH", f"{STOCK}/{stocked['mathi']}/settings", json={"online_buffer_qty": 5}
    )
    assert settings.status_code == 403

    cleaner, _ = employee_session(make_api, owner, ["wastage.record"])
    assert waste(cleaner, stocked["mathi"], 100).status_code == 201
    assert cleaner.get(WASTAGE).status_code == 200  # can read what they record
    assert cleaner.get(STOCK).status_code == 403
    assert adjust(cleaner, stocked["mathi"], "OUT", 100).status_code == 403

    seller, _ = employee_session(make_api, owner, ["walkin.sell"])
    refused = seller.get(ADJUSTMENTS)
    assert refused.status_code == 403
    assert refused.get_json()["error"]["details"]["required_any_of"] == [
        "stock.view",
        "stock.adjust",
    ]


def test_stalls_cannot_see_or_change_each_others_stock(owner, stocked, make_api, db_app, admin):
    other = make_api()
    theirs = stall_with_products(other, db_app, admin, n=2, catalog=stocked["_catalog"])
    adj = adjust(owner, stocked["mathi"], "IN", 100, "FOUND_STOCK").get_json()["adjustment"]
    loss = waste(owner, stocked["mathi"], 100).get_json()["entry"]
    batch = stock_of(owner, stocked["mathi"])["batches"][0]["id"]

    assert code(other.get(f"{STOCK}/{stocked['mathi']}")) == "PRODUCT_NOT_FOUND"
    assert code(adjust(other, stocked["mathi"], "OUT", 100)) == "PRODUCT_NOT_FOUND"
    assert code(waste(other, stocked["mathi"], 100)) == "PRODUCT_NOT_FOUND"
    assert code(other.get(f"{MOVEMENTS}?product={stocked['mathi']}")) == "PRODUCT_NOT_FOUND"
    assert code(other.get(f"{BATCHES}/{batch}")) == "BATCH_NOT_FOUND"
    assert code(other.get(f"{ADJUSTMENTS}/{adj['id']}")) == "ADJUSTMENT_NOT_FOUND"
    assert code(other.get(f"{WASTAGE}/{loss['id']}")) == "WASTAGE_NOT_FOUND"
    patched = other.request(
        "PATCH", f"{STOCK}/{stocked['mathi']}/settings", json={"online_buffer_qty": 5}
    )
    assert code(patched) == "PRODUCT_NOT_FOUND"
    # Their own views show none of stall A's data
    assert other.get(MOVEMENTS).get_json()["movements"] == []
    assert other.get(ADJUSTMENTS).get_json()["adjustments"] == []
    assert other.get(SUMMARY).get_json()["products"] == []
    assert {r["product"]["id"] for r in other.get(STOCK).get_json()["stock"]} == {
        theirs["mathi"],
        theirs["ayala"],
        theirs["njandu"],
    }
    assert stock_of(owner, stocked["mathi"])["on_hand_qty"] == 10_000


def test_database_rejects_cross_stall_inventory_rows(owner, stocked, make_api, db_app, admin):
    other = make_api()
    theirs = stall_with_products(other, db_app, admin, n=2, catalog=stocked["_catalog"])
    mine = ids(db_app, stocked["mathi"])
    foreign = ids(db_app, theirs["mathi"], owner_email="owner2@example.com")
    with db_app.app_context():
        for sql in (
            "INSERT INTO stock_adjustments (public_id, tenant_id, stall_id, product_id, "
            "qty_delta, reason_code, business_date, client_txn_id, created_by) VALUES "
            "('01JBZ3M5Q8W4E2R6T7Y9V0A1BP', :t, :s, :p, 5, 'FOUND_STOCK', CURDATE(), "
            "'8b0f4c3e-5a8d-4f8e-9c51-2b7f0d6e1a90', :u)",
            "INSERT INTO wastage_entries (public_id, tenant_id, stall_id, product_id, loss_type, "
            "quantity, reason_code, business_date, client_txn_id, created_by) VALUES "
            "('01JBZ3M5Q8W4E2R6T7Y9V0A1BQ', :t, :s, :p, 'WASTAGE', 5, 'SPOILED', CURDATE(), "
            "'8b0f4c3e-5a8d-4f8e-9c51-2b7f0d6e1a91', :u)",
            "INSERT INTO stock_reservations (public_id, tenant_id, stall_id, product_id, "
            "source_type, source_id, qty) VALUES "
            "('01JBZ3M5Q8W4E2R6T7Y9V0A1BR', :t, :s, :p, 'ORDER_ITEM', 1, 5)",
        ):
            # stall A's tenant and stall with stall B's product: composite FK refuses it
            with pytest.raises(sa.exc.IntegrityError):
                db.session.execute(
                    sa.text(sql),
                    {
                        "t": mine.tenant_id,
                        "s": mine.stall_id,
                        "p": foreign.product_id,
                        "u": mine.actor_id,
                    },
                )
            db.session.rollback()
