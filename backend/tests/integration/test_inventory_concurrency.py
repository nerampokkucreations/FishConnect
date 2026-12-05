"""Simultaneous stock changes against real MySQL (SRS AC-M08-4, DATABASE_DESIGN §6.4).

Every test starts N threads at the same instant (a barrier), each with its own app
context, session and database connection. The assertions check the outcome rules:
exactly the right number of winners, no negative stock, no lost or doubled update, no
deadlock left unhandled, and a ledger that still reconciles.
"""

import uuid

import pytest
import sqlalchemy as sa

from app.core.time import utcnow
from app.extensions import db
from app.modules.inventory import ledger, reservations
from app.modules.inventory.models import BatchOrigin, MovementType
from tests.helpers import PASSWORD
from tests.inventory_helpers import (
    ADJUSTMENTS,
    WASTAGE,
    fully_reconciled,
    ids,
    level,
    receive,
    run_concurrently,
)
from tests.purchase_helpers import count, stall_with_products
from tests.stall_helpers import admin_client

pytestmark = pytest.mark.db


@pytest.fixture
def admin(db_app, make_api):
    return admin_client(db_app, make_api)


@pytest.fixture
def products(api, db_app, admin):
    return stall_with_products(api, db_app, admin)


def _stock(api, product, qty):
    receive(api, [(product, qty, "100")])


def _reserve(who, source_id, qty):
    reservation = reservations.reserve(
        tenant_id=who.tenant_id,
        stall_id=who.stall_id,
        product_id=who.product_id,
        source_id=source_id,
        qty=qty,
    )
    db.session.commit()
    return reservation.id


def _outcomes(results):
    ok = [value for status, value in results if status == "ok"]
    errors = [value for status, value in results if status == "err"]
    return ok, errors


def test_two_customers_racing_for_the_last_kilo(api, db_app, products):
    """AC-M08-4: two simultaneous orders for the last 1 kg - exactly one succeeds."""
    _stock(api, products["mathi"], 1_000)
    who = ids(db_app, products["mathi"])
    for attempt in range(5):  # repeat: a race that passes once could be luck
        results = run_concurrently(db_app, 2, lambda i, a=attempt: _reserve(who, a * 10 + i, 1_000))
        ok, errors = _outcomes(results)
        assert len(ok) == 1, results
        assert len(errors) == 1 and isinstance(errors[0], ledger.InsufficientStockError)
        assert errors[0].available == 0
        assert level(db_app, who.product_id)["reserved"] == 1_000
        with db_app.app_context():  # free the kilo for the next round
            reservations.release(
                stall_id=who.stall_id, source_id=_winner_source(ok, db_app), reason="CANCELLED"
            )
            db.session.commit()
    assert count(db_app, "stock_reservations", "status = 'ACTIVE'") == 0
    assert fully_reconciled(db_app)


def _winner_source(ok, app) -> int:
    """source_id of the winning reservation (by its primary key)."""
    with app.app_context():
        return db.session.execute(
            sa.text("SELECT source_id FROM stock_reservations WHERE id = :i"), {"i": ok[0]}
        ).scalar_one()


def test_many_orders_never_oversell(api, db_app, products):
    """8 customers want 1 kg each; there are 5 kg. Exactly 5 orders get stock."""
    _stock(api, products["mathi"], 5_000)
    who = ids(db_app, products["mathi"])
    results = run_concurrently(db_app, 8, lambda i: _reserve(who, 100 + i, 1_000))
    ok, errors = _outcomes(results)
    assert len(ok) == 5 and len(errors) == 3
    assert all(isinstance(e, ledger.InsufficientStockError) for e in errors)
    stock = level(db_app, who.product_id)
    assert (stock["on_hand"], stock["reserved"]) == (5_000, 5_000)
    assert count(db_app, "stock_reservations", "status = 'ACTIVE'") == 5
    assert fully_reconciled(db_app)


def test_multi_product_orders_in_opposite_order_do_not_deadlock(api, db_app, products):
    """Orders list products in different orders; locks are always taken in ascending
    product id, so the transactions queue instead of deadlocking."""
    receive(api, [(products["mathi"], 20_000, "100"), (products["ayala"], 20_000, "200")])
    mathi, ayala = ids(db_app, products["mathi"]), ids(db_app, products["ayala"])

    def order(i):
        first, second = (mathi, ayala) if i % 2 else (ayala, mathi)
        for round_ in range(5):
            base = 1_000 * i + 10 * round_
            reservations.reserve_lines(
                tenant_id=mathi.tenant_id,
                stall_id=mathi.stall_id,
                lines=[
                    reservations.Line(product_id=first.product_id, source_id=base + 1, qty=500),
                    reservations.Line(product_id=second.product_id, source_id=base + 2, qty=500),
                ],
            )
            db.session.commit()
        return True

    ok, errors = _outcomes(run_concurrently(db_app, 6, order))
    assert errors == [] and len(ok) == 6
    # 6 customers x 5 orders x 0.5 kg = 15 kg reserved of each product
    assert level(db_app, mathi.product_id)["reserved"] == 15_000
    assert level(db_app, ayala.product_id)["reserved"] == 15_000
    assert fully_reconciled(db_app)


def test_simultaneous_wastage_over_http_never_goes_negative(api, make_api, db_app, products):
    """Six staff phones record 3 kg of wastage at once from 10 kg: three succeed, three
    get INSUFFICIENT_STOCK, and the remaining 1 kg is exact."""
    _stock(api, products["mathi"], 10_000)
    clients = []
    for _ in range(6):
        client = make_api()
        assert client.login("owner1@example.com", PASSWORD).status_code == 200
        clients.append(client)

    def record(i):
        response = clients[i].post(
            WASTAGE,
            {
                "client_txn_id": str(uuid.uuid4()),
                "product": products["mathi"],
                "quantity": 3_000,
                "reason_code": "SPOILED",
            },
        )
        return response.status_code, (response.get_json().get("error") or {}).get("code")

    ok, errors = _outcomes(run_concurrently(db_app, 6, record))
    assert errors == []
    assert sorted(ok) == [(201, None)] * 3 + [(422, "INSUFFICIENT_STOCK")] * 3
    assert level(db_app, ids(db_app, products["mathi"]).product_id)["on_hand"] == 1_000
    assert count(db_app, "wastage_entries") == 3
    assert count(db_app, "stock_movements", "movement_type = 'WASTAGE'") == 3
    assert fully_reconciled(db_app)


def test_duplicate_submissions_racing_post_stock_once(api, make_api, db_app, products):
    """A double tap / retry storm: six identical requests with one client_txn_id arrive
    together. One adjustment and one movement are created; all six get the same answer."""
    _stock(api, products["mathi"], 10_000)
    clients = []
    for _ in range(6):
        client = make_api()
        assert client.login("owner1@example.com", PASSWORD).status_code == 200
        clients.append(client)
    body = {
        "client_txn_id": str(uuid.uuid4()),
        "product": products["mathi"],
        "direction": "OUT",
        "quantity": 2_500,
        "reason_code": "COUNT_CORRECTION",
    }

    def submit(i):
        response = clients[i].post(ADJUSTMENTS, body)
        return response.status_code, response.get_json()["adjustment"]["id"]

    ok, errors = _outcomes(run_concurrently(db_app, 6, submit))
    assert errors == []
    statuses = sorted(status for status, _ in ok)
    assert statuses == [200] * 5 + [201]
    assert len({adjustment_id for _, adjustment_id in ok}) == 1
    assert count(db_app, "stock_adjustments") == 1
    assert count(db_app, "stock_movements", "movement_type = 'ADJUSTMENT_MINUS'") == 1
    assert level(db_app, ids(db_app, products["mathi"]).product_id)["on_hand"] == 7_500
    assert fully_reconciled(db_app)


def test_finalize_and_cancel_racing_on_one_order_line(api, db_app, products):
    """Staff finalize a line while the customer cancels it: exactly one wins, and the
    hold is never released twice or sold after release."""
    _stock(api, products["mathi"], 5_000)
    who = ids(db_app, products["mathi"])
    for round_ in range(4):
        source_id = 500 + round_
        with db_app.app_context():
            _reserve(who, source_id, 1_000)

        def act(i, source_id=source_id):
            if i == 0:
                reservations.consume(
                    stall_id=who.stall_id,
                    source_id=source_id,
                    actual_qty=1_000,
                    actor_id=who.actor_id,
                    business_date=who.posting().business_date,
                )
            else:
                reservations.release(stall_id=who.stall_id, source_id=source_id, reason="CANCELLED")
            db.session.commit()
            return i

        results = run_concurrently(db_app, 2, act)
        with db_app.app_context():
            status = db.session.execute(
                sa.text("SELECT status FROM stock_reservations WHERE source_id = :s"),
                {"s": source_id},
            ).scalar_one()
        consume_result = results[0]
        if status == "CONSUMED":  # finalize won; the cancel then found it closed
            assert consume_result[0] == "ok"
        else:  # cancel won; the finalize was refused and rolled back
            assert status == "RELEASED"
            assert consume_result[0] == "err"
            assert isinstance(consume_result[1], reservations.ReservationError)
        assert level(db_app, who.product_id)["reserved"] == 0
    sold = count(db_app, "stock_reservations", "status = 'CONSUMED'")
    assert level(db_app, who.product_id)["on_hand"] == 5_000 - 1_000 * sold
    assert fully_reconciled(db_app)


def test_walk_in_sale_racing_an_online_reservation(api, db_app, products):
    """A walk-in sale (never blocked by reservations, CR-19) and an online order race for
    the last 2 kg. Both may succeed, but stock never goes negative: the order is then
    over-reserved and its finalization is refused."""
    _stock(api, products["mathi"], 2_000)
    who = ids(db_app, products["mathi"])

    def act(i):
        if i == 0:
            ledger.issue(
                who.posting(),
                2_000,
                movement_type=MovementType.SALE_WALKIN,
                source_type="WALKIN_ITEM",
                source_id=1,
                key_prefix="WI:1:SALE",
            )
        else:
            _reserve(who, 900, 2_000)
        db.session.commit()
        return i

    ok, errors = _outcomes(run_concurrently(db_app, 2, act))
    stock = level(db_app, who.product_id)
    assert stock["on_hand"] >= 0
    if len(ok) == 2:  # both won: the order now needs attention
        assert (stock["on_hand"], stock["reserved"]) == (0, 2_000)
        with db_app.app_context():
            with pytest.raises(ledger.InsufficientStockError):
                reservations.consume(
                    stall_id=who.stall_id,
                    source_id=900,
                    actual_qty=2_000,
                    actor_id=who.actor_id,
                    business_date=who.posting().business_date,
                )
            db.session.rollback()
    else:  # the sale went first and the order saw nothing available
        assert ok == [0] and isinstance(errors[0], ledger.InsufficientStockError)
    assert fully_reconciled(db_app)


def test_first_stock_of_a_new_product_from_two_places_at_once(api, db_app, products):
    """No stock_levels row exists yet; two arrivals create it simultaneously. Both are
    kept (INSERT ... ON DUPLICATE KEY UPDATE, then a row lock)."""
    who = ids(db_app, products["ayala"])

    def arrive(i):
        ledger.receive(
            who.posting(),
            1_000 + i,
            origin=BatchOrigin.ADJUSTMENT,
            movement_type=MovementType.ADJUSTMENT_PLUS,
            source_type="TEST",
            source_id=i,
            posting_key=f"TEST:{i}",
            unit_cost=None,
            arrived_at=utcnow(),
        )
        db.session.commit()
        return i

    ok, errors = _outcomes(run_concurrently(db_app, 4, arrive))
    assert errors == [] and sorted(ok) == [0, 1, 2, 3]
    assert level(db_app, who.product_id)["on_hand"] == 4_006
    assert count(db_app, "stock_levels") == 1
    assert fully_reconciled(db_app)
