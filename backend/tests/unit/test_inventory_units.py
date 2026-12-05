"""Inventory rules that need no database: validation, costing, status and retry logic."""

from decimal import Decimal
from types import SimpleNamespace

import pytest
from marshmallow import ValidationError
from sqlalchemy.exc import OperationalError

from app.modules.catalog.models import StockUnit
from app.modules.inventory import tx
from app.modules.inventory.errors import StockConflict
from app.modules.inventory.ledger import Take, stock_value, takes_value
from app.modules.inventory.reservations import online_available
from app.modules.inventory.schemas import AdjustmentSchema, LossSchema, StockSettingsSchema
from app.modules.inventory.stock import low_stock_limit, stock_status

D = Decimal
ULID = "01JBZ3M5Q8W4E2R6T7Y9V0A1BP"
TXN = "8b0f4c3e-5a8d-4f8e-9c51-2b7f0d6e1a90"


def _level(on_hand=0, reserved=0, buffer=0, sold_out=False):
    return SimpleNamespace(
        on_hand_qty=on_hand,
        reserved_qty=reserved,
        online_buffer_qty=buffer,
        is_sold_out_online=sold_out,
    )


def _product(min_qty=250, threshold=None):
    return SimpleNamespace(min_qty=min_qty, low_stock_threshold_qty=threshold)


# ---------------------------------------------------------------- availability and status


def test_online_available_matches_the_acceptance_criterion():
    # AC-M08-1: on-hand 5.000, reserved 0, buffer 1.000 -> online available 4.000
    assert online_available(_level(5000, 0, 1000)) == 4000
    assert online_available(_level(5000, 4500, 1000)) == 0  # never below zero
    assert online_available(_level(5000, sold_out=True)) == 0  # BR-M08-4
    assert online_available(None) == 0


def test_low_stock_limit_and_status():
    # BR-M08-5: max(min order qty x 3, threshold)
    assert low_stock_limit(_product(250)) == 750
    assert low_stock_limit(_product(250, threshold=5000)) == 5000
    assert low_stock_limit(_product(1, threshold=None)) == 3
    product = _product(250, threshold=2000)
    assert stock_status(product, None) == "OUT_OF_STOCK"
    assert stock_status(product, _level(0)) == "OUT_OF_STOCK"
    assert stock_status(product, _level(1000, reserved=1500)) == "OVER_RESERVED"
    assert stock_status(product, _level(1999)) == "LOW_STOCK"
    assert stock_status(product, _level(3000, reserved=1500)) == "LOW_STOCK"
    assert stock_status(product, _level(4000, buffer=2001)) == "LOW_STOCK"
    assert stock_status(product, _level(2000)) == "IN_STOCK"


def test_stock_value_per_kg_and_per_piece():
    assert stock_value(1500, D("100.0000"), StockUnit.GRAMS) == D("150.00")
    assert stock_value(333, D("90.5000"), StockUnit.GRAMS) == D("30.14")
    assert stock_value(3, D("45.5000"), StockUnit.PIECES) == D("136.50")
    assert stock_value(1000, None, StockUnit.GRAMS) is None


def test_takes_value_is_unknown_if_any_batch_cost_is_unknown():
    def take(qty, cost):
        return Take(batch=None, qty=qty, unit_cost=cost, movement=None)

    known = [take(2000, D("100")), take(500, D("120"))]
    assert takes_value(known, StockUnit.GRAMS) == D("260.00")
    assert takes_value([*known, take(100, None)], StockUnit.GRAMS) is None
    assert takes_value([], StockUnit.GRAMS) == D("0.00")


# ---------------------------------------------------------------- request validation


def _adjustment(**overrides):
    return {
        "client_txn_id": TXN,
        "product": ULID,
        "direction": "IN",
        "quantity": 1500,
        "reason_code": "FOUND_STOCK",
        **overrides,
    }


def test_adjustment_schema_accepts_integer_grams():
    data = AdjustmentSchema().load(_adjustment(unit_cost="80.50"))
    assert data["quantity"] == 1500 and data["unit_cost"] == D("80.50")


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"quantity": 0}, "quantity"),
        ({"quantity": -500}, "quantity"),
        ({"quantity": "1500"}, "quantity"),  # strict integers only
        ({"quantity": 1.5}, "quantity"),
        ({"quantity": 2_000_001}, "quantity"),
        ({"direction": "UP"}, "direction"),
        ({"direction": "OUT", "reason_code": "FOUND_STOCK"}, "reason_code"),
        ({"direction": "OUT", "reason_code": "COUNT_CORRECTION", "unit_cost": "10"}, "unit_cost"),
        ({"reason_code": "OTHER"}, "note"),  # OTHER needs a note
        ({"reason_code": "DAY_CLOSE_VARIANCE"}, "reason_code"),  # system-only reason
        ({"client_txn_id": "abc"}, "client_txn_id"),
        ({"tenant_id": 7}, "tenant_id"),  # tenant comes from the server
        ({"cost_value": "1.00"}, "cost_value"),  # computed by the server
    ],
)
def test_adjustment_schema_rejects(overrides, field):
    with pytest.raises(ValidationError) as exc:
        AdjustmentSchema().load(_adjustment(**overrides))
    assert field in exc.value.messages, exc.value.messages


def test_loss_schema_reasons_follow_the_loss_type():
    base = {"client_txn_id": TXN, "product": ULID, "quantity": 300}
    assert LossSchema().load({**base, "reason_code": "SPOILED"})["loss_type"] == "WASTAGE"
    damage = LossSchema().load({**base, "loss_type": "DAMAGE", "reason_code": "DAMAGED_HANDLING"})
    assert damage["loss_type"] == "DAMAGE"
    for body, field in [
        ({**base, "loss_type": "DAMAGE", "reason_code": "SPOILED"}, "reason_code"),
        ({**base, "reason_code": "DAMAGED_IN_TRANSIT"}, "reason_code"),
        ({**base, "reason_code": "OTHER"}, "note"),
        ({**base, "loss_type": "THEFT", "reason_code": "OTHER"}, "loss_type"),
        ({**base, "quantity": 0, "reason_code": "SPOILED"}, "quantity"),
    ]:
        with pytest.raises(ValidationError) as exc:
            LossSchema().load(body)
        assert field in exc.value.messages, (body, exc.value.messages)


def test_stock_settings_schema():
    assert StockSettingsSchema().load({"online_buffer_qty": 1000}) == {"online_buffer_qty": 1000}
    for body in ({}, {"online_buffer_qty": -1}, {"online_buffer_qty": "5"}, {"on_hand_qty": 5}):
        with pytest.raises(ValidationError):
            StockSettingsSchema().load(body)


# ---------------------------------------------------------------- deadlock retry


class _FakeSession:
    def __init__(self):
        self.commits = 0
        self.rollbacks = 0

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def _db_error(code: int) -> OperationalError:
    return OperationalError("UPDATE stock_levels ...", {}, Exception(code, "simulated"))


@pytest.fixture
def fake_db(monkeypatch):
    session = _FakeSession()
    monkeypatch.setattr(tx, "db", SimpleNamespace(session=session))
    monkeypatch.setattr(tx.time, "sleep", lambda _: None)
    return session


def test_atomic_retries_a_deadlock_then_commits_once(fake_db):
    calls = []

    def work():
        calls.append(1)
        if len(calls) < 3:
            raise _db_error(1213)
        return "done"

    assert tx.atomic(work) == "done"
    assert len(calls) == 3 and fake_db.commits == 1 and fake_db.rollbacks == 2


def test_atomic_gives_up_with_stock_conflict(fake_db):
    def work():
        raise _db_error(1205)

    with pytest.raises(StockConflict):
        tx.atomic(work)
    assert fake_db.commits == 0 and fake_db.rollbacks == 3


def test_atomic_does_not_retry_other_errors(fake_db):
    calls = []

    def work():
        calls.append(1)
        raise _db_error(2013)  # lost connection: not retried

    with pytest.raises(OperationalError):
        tx.atomic(work)

    def broken():
        calls.append(1)
        raise RuntimeError("bug")

    with pytest.raises(RuntimeError):
        tx.atomic(broken)
    assert len(calls) == 2 and fake_db.commits == 0 and fake_db.rollbacks == 2
