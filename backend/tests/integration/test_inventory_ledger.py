"""Ledger and reservation rules at the service and database level.

* Reservations: hold, release, finalize (SRS CR-16 to CR-18, AC-M08-1..3).
* Restoration of sold stock into its original batches, at most once (DATABASE_DESIGN §7.2).
* Stock never goes negative - in the services and in MySQL CHECK constraints.
* Postings are idempotent and the ledger is append-only.
* A failure anywhere rolls back the whole posting.
"""

from datetime import timedelta

import pymysql
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError

from app.core.time import utcnow
from app.extensions import db
from app.modules.inventory import adjustments, ledger, reservations
from app.modules.inventory.common import today_ist
from app.modules.inventory.models import MovementType
from tests.helpers import code
from tests.inventory_helpers import adjust, fully_reconciled, ids, level, receive, waste
from tests.purchase_helpers import count, stall_with_products
from tests.stall_helpers import admin_client

pytestmark = pytest.mark.db


@pytest.fixture
def admin(db_app, make_api):
    return admin_client(db_app, make_api)


@pytest.fixture
def stocked(api, db_app, admin):
    products = stall_with_products(api, db_app, admin)
    receive(api, [(products["mathi"], 5_000, "100"), (products["njandu"], 10, "45")])
    return products


@pytest.fixture
def mathi(db_app, stocked):
    return ids(db_app, stocked["mathi"])


def _reserve(who, source_id, qty, **extra):
    return reservations.reserve(
        tenant_id=who.tenant_id,
        stall_id=who.stall_id,
        product_id=who.product_id,
        source_id=source_id,
        qty=qty,
        **extra,
    )


def _consume(who, source_id, actual):
    return reservations.consume(
        stall_id=who.stall_id,
        source_id=source_id,
        actual_qty=actual,
        actor_id=who.actor_id,
        business_date=today_ist(),
    )


# ---------------------------------------------------------------- reservations


def test_buffer_limits_what_can_be_reserved(db_app, mathi):
    with db_app.app_context():
        db.session.execute(
            sa.text("UPDATE stock_levels SET online_buffer_qty = 1000 WHERE product_id = :p"),
            {"p": mathi.product_id},
        )
        db.session.commit()
        # AC-M08-1: 5.000 on hand, buffer 1.000 -> 4.000 available online
        _reserve(mathi, 1, 3_200)
        db.session.commit()
        # AC-M08-2: 0.800 available, 1.000 requested -> refused, nothing held
        with pytest.raises(ledger.InsufficientStockError) as exc:
            _reserve(mathi, 2, 1_000)
        assert (exc.value.available, exc.value.requested) == (800, 1_000)
        db.session.rollback()
    assert level(db_app, mathi.product_id)["reserved"] == 3_200
    assert count(db_app, "stock_reservations") == 1


def test_reserve_is_idempotent_per_order_line(db_app, mathi):
    with db_app.app_context():
        first = _reserve(mathi, 1, 1_000)
        db.session.commit()
        again = _reserve(mathi, 1, 1_000)
        assert again.id == first.id
        with pytest.raises(reservations.ReservationError):
            _reserve(mathi, 1, 2_000)
        db.session.rollback()
    assert level(db_app, mathi.product_id)["reserved"] == 1_000


def test_sold_out_switch_blocks_new_reservations(db_app, mathi):
    with db_app.app_context():
        db.session.execute(
            sa.text("UPDATE stock_levels SET is_sold_out_online = 1 WHERE product_id = :p"),
            {"p": mathi.product_id},
        )
        db.session.commit()
        with pytest.raises(ledger.InsufficientStockError):
            _reserve(mathi, 1, 100)
        db.session.rollback()


def test_finalize_posts_the_actual_weight(db_app, mathi):
    with db_app.app_context():
        _reserve(mathi, 1, 1_000)
        db.session.commit()
        # AC-M08-3: reserved 1.000, weighed 1.060 -> reserved -1.000, on-hand -1.060
        takes = _consume(mathi, 1, 1_060)
        db.session.commit()
        assert [t.qty for t in takes] == [1_060]
        assert _consume(mathi, 1, 1_060) == []  # repeated finalization changes nothing
        db.session.commit()
        sale = db.session.execute(
            sa.text("SELECT qty_delta FROM stock_movements WHERE movement_type = 'SALE_ONLINE'")
        ).scalar_one()
    assert sale == -1_060
    assert level(db_app, mathi.product_id) == {
        "on_hand": 3_940,
        "reserved": 0,
        "buffer": 0,
        "sold_out": False,
    }
    assert fully_reconciled(db_app)


def test_finalize_can_not_take_stock_below_zero(db_app, mathi, api, stocked):
    with db_app.app_context():
        _reserve(mathi, 1, 4_000)
        db.session.commit()
    waste(api, stocked["mathi"], 4_500)  # only 0.5 kg physically left
    with db_app.app_context():
        with pytest.raises(ledger.InsufficientStockError):
            _consume(mathi, 1, 4_000)
        db.session.rollback()
        status = db.session.execute(sa.text("SELECT status FROM stock_reservations")).scalar()
    assert status == "ACTIVE"  # rolled back: still held, nothing sold
    assert level(db_app, mathi.product_id)["on_hand"] == 500
    assert count(db_app, "stock_movements", "movement_type = 'SALE_ONLINE'") == 0


def test_release_returns_the_hold_once(db_app, mathi):
    with db_app.app_context():
        _reserve(mathi, 1, 2_000)
        db.session.commit()
        released = reservations.release(stall_id=mathi.stall_id, source_id=1, reason="REJECTED")
        db.session.commit()
        assert (released.status, released.close_reason) == ("RELEASED", "REJECTED")
        reservations.release(stall_id=mathi.stall_id, source_id=1, reason="CANCELLED")
        db.session.commit()
        with pytest.raises(reservations.ReservationError):
            _consume(mathi, 1, 2_000)  # a released line can't be sold
        db.session.rollback()
        with pytest.raises(reservations.ReservationError):
            reservations.release(stall_id=mathi.stall_id, source_id=1, reason="FINALIZED")
    assert level(db_app, mathi.product_id)["reserved"] == 0


def test_expired_reservations_are_released(db_app, mathi):
    now = utcnow()
    with db_app.app_context():
        _reserve(mathi, 1, 1_000, expires_at=now - timedelta(minutes=5))
        _reserve(mathi, 2, 1_000, expires_at=now + timedelta(hours=1))
        _reserve(mathi, 3, 1_000)  # no expiry
        db.session.commit()
        assert reservations.expire_due(now) == 1
        db.session.commit()
        assert reservations.expire_due(now) == 0
        rows = db.session.execute(
            sa.text("SELECT source_id, status, close_reason FROM stock_reservations ORDER BY 1")
        ).all()
    assert [tuple(r) for r in rows] == [
        (1, "RELEASED", "EXPIRED"),
        (2, "ACTIVE", None),
        (3, "ACTIVE", None),
    ]
    assert level(db_app, mathi.product_id)["reserved"] == 2_000


def test_multi_line_reservation_is_all_or_nothing(db_app, stocked, mathi):
    njandu = ids(db_app, stocked["njandu"])
    with db_app.app_context():
        with pytest.raises(ledger.InsufficientStockError):
            reservations.reserve_lines(
                tenant_id=mathi.tenant_id,
                stall_id=mathi.stall_id,
                lines=[
                    reservations.Line(product_id=mathi.product_id, source_id=1, qty=1_000),
                    reservations.Line(product_id=njandu.product_id, source_id=2, qty=11),
                ],
            )
        db.session.rollback()
    assert count(db_app, "stock_reservations") == 0
    assert level(db_app, mathi.product_id)["reserved"] == 0


# ---------------------------------------------------------------- sales and restoration


def test_sale_void_restores_the_original_batches_once(db_app, api, stocked, mathi):
    receive(api, [(stocked["mathi"], 2_000, "120")])  # second batch
    with db_app.app_context():
        takes = ledger.issue(
            mathi.posting(),
            6_000,
            movement_type=MovementType.SALE_WALKIN,
            source_type="WALKIN_ITEM",
            source_id=9,
            key_prefix="WI:9:SALE",
        )
        db.session.commit()
        assert [t.qty for t in takes] == [5_000, 1_000]  # FIFO
        restored = ledger.restore(mathi.posting(), source_type="WALKIN_ITEM", source_id=9)
        db.session.commit()
        assert restored == 6_000
        assert ledger.restore(mathi.posting(), source_type="WALKIN_ITEM", source_id=9) == 0
        db.session.commit()
        batches = db.session.execute(
            sa.text("SELECT remaining_qty, status FROM inventory_batches ORDER BY id")
        ).all()
    assert [tuple(b) for b in batches if b[0] in (5_000, 2_000)] == [
        (5_000, "OPEN"),
        (2_000, "OPEN"),
    ]
    assert count(db_app, "stock_movements", "movement_type = 'VOID_REVERSAL'") == 2
    assert level(db_app, mathi.product_id)["on_hand"] == 7_000
    assert fully_reconciled(db_app)


def test_partial_return_restores_only_the_returned_quantity(db_app, mathi):
    with db_app.app_context():
        ledger.issue(
            mathi.posting(),
            2_000,
            movement_type=MovementType.SALE_ONLINE,
            source_type="ORDER_ITEM",
            source_id=4,
            key_prefix="OI:4:SALE",
        )
        restored = ledger.restore(
            mathi.posting(),
            source_type="ORDER_ITEM",
            source_id=4,
            movement_type=MovementType.RETURN_TO_STOCK,
            qty=500,
        )
        db.session.commit()
    assert restored == 500
    assert level(db_app, mathi.product_id)["on_hand"] == 3_500
    assert fully_reconciled(db_app)


# ---------------------------------------------------------------- database guarantees


def test_database_refuses_negative_stock(db_app, mathi):
    with db_app.app_context():
        for sql in (
            "UPDATE stock_levels SET on_hand_qty = -1 WHERE product_id = :p",
            "UPDATE stock_levels SET reserved_qty = -1 WHERE product_id = :p",
            "UPDATE inventory_batches SET remaining_qty = -1 WHERE product_id = :p",
            "UPDATE inventory_batches SET remaining_qty = received_qty + 1 WHERE product_id = :p",
            "UPDATE stock_reservations SET qty = 0",
        ):
            with pytest.raises((IntegrityError, OperationalError)):
                db.session.execute(sa.text(sql), {"p": mathi.product_id})
                db.session.execute(  # make sure the reservations statement has a row
                    sa.text(
                        "INSERT INTO stock_reservations (public_id, tenant_id, stall_id, "
                        "product_id, source_type, source_id, qty) VALUES "
                        "('01JBZ3M5Q8W4E2R6T7Y9V0A1BP', :t, :s, :p, 'ORDER_ITEM', 1, 0)"
                    ),
                    {"t": mathi.tenant_id, "s": mathi.stall_id, "p": mathi.product_id},
                )
            db.session.rollback()
    assert level(db_app, mathi.product_id)["on_hand"] == 5_000


def test_ledger_is_append_only_and_postings_are_unique(db_app, mathi):
    with db_app.app_context():
        for sql in ("UPDATE stock_movements SET qty_delta = 1", "DELETE FROM stock_movements"):
            with pytest.raises(DBAPIError) as exc:
                db.session.execute(sa.text(sql))
            assert "append-only" in str(exc.value.orig).lower() or "45000" in str(exc.value)
            db.session.rollback()
        args = {
            "movement_type": MovementType.WASTAGE,
            "source_type": "WASTAGE",
            "source_id": 1,
            "key_prefix": "WST:1",
        }
        ledger.issue(mathi.posting(), 100, **args)
        with pytest.raises(IntegrityError):  # the same posting twice: unique posting_key
            ledger.issue(mathi.posting(), 100, **args)
        db.session.rollback()
        with pytest.raises((IntegrityError, OperationalError)):  # unknown movement type
            db.session.execute(
                sa.text(
                    "INSERT INTO stock_movements (tenant_id, stall_id, product_id, batch_id, "
                    "movement_type, qty_delta, source_type, source_id, posting_key, "
                    "business_date, created_by) SELECT tenant_id, stall_id, product_id, "
                    "batch_id, 'GIFT', -1, 'TEST', 1, 'gift:1', business_date, created_by "
                    "FROM stock_movements LIMIT 1"
                )
            )
        db.session.rollback()
    assert count(db_app, "stock_movements") == 2  # the two arrivals only
    assert level(db_app, mathi.product_id)["on_hand"] == 5_000


def test_failed_adjustment_saves_nothing(db_app, api, stocked, mathi, monkeypatch):
    before = {t: count(db_app, t) for t in ("stock_adjustments", "stock_movements", "audit_logs")}

    def broken_audit(*_, **__):
        raise RuntimeError("simulated crash after the stock was posted")

    monkeypatch.setattr(adjustments, "audit", broken_audit)
    response = adjust(api, stocked["mathi"], "OUT", 1_000)
    assert response.status_code == 500
    after = {t: count(db_app, t) for t in before}
    assert after == before
    assert level(db_app, mathi.product_id)["on_hand"] == 5_000
    assert fully_reconciled(db_app)


def test_deadlock_is_retried_transparently(db_app, api, stocked, mathi, monkeypatch):
    original = ledger.issue
    calls = []

    def deadlock_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError(
                "UPDATE", {}, pymysql.err.OperationalError(1213, "Deadlock found")
            )
        return original(*args, **kwargs)

    monkeypatch.setattr(ledger, "issue", deadlock_once)
    response = waste(api, stocked["mathi"], 1_000)
    assert response.status_code == 201, response.get_json()
    assert len(calls) == 2
    assert count(db_app, "wastage_entries") == 1
    assert level(db_app, mathi.product_id)["on_hand"] == 4_000


def test_repeated_deadlocks_end_in_stock_conflict(db_app, api, stocked, mathi, monkeypatch):
    def always_deadlock(*_, **__):
        raise OperationalError("UPDATE", {}, pymysql.err.OperationalError(1213, "Deadlock"))

    monkeypatch.setattr(ledger, "issue", always_deadlock)
    monkeypatch.setattr("app.modules.inventory.tx.time.sleep", lambda _: None)
    response = waste(api, stocked["mathi"], 1_000)
    assert response.status_code == 409 and code(response) == "STOCK_CONFLICT"
    assert count(db_app, "wastage_entries") == 0
    assert level(db_app, mathi.product_id)["on_hand"] == 5_000
