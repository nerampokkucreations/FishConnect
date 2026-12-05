"""Purchase cost calculations and request validation (no database)."""

from decimal import Decimal

import pytest
from marshmallow import ValidationError

from app.modules.catalog.models import StockUnit
from app.modules.purchasing.errors import AmountMismatch
from app.modules.purchasing.purchases import allocate, billing_units, landed_unit_cost, line_price
from app.modules.purchasing.schemas import (
    ChargeSchema,
    PurchaseCreateSchema,
    PurchaseLineSchema,
    SupplierSchema,
)

D = Decimal
ULID = "01JBZ3M5Q8W4E2R6T7Y9V0A1BP"
TXN = "8b0f4c3e-5a8d-4f8e-9c51-2b7f0d6e1a90"


def test_allocation_is_proportional_and_exact():
    assert allocate(D("800.00"), [60000, 44000]) == [D("461.54"), D("338.46")]
    assert sum(allocate(D("100.00"), [1, 1, 1])) == D("100.00")
    assert allocate(D("100.00"), [1, 1, 1]) == [D("33.34"), D("33.33"), D("33.33")]
    assert allocate(D("0.00"), [5, 7]) == [D("0.00"), D("0.00")]
    assert allocate(D("10.00"), [0, 0]) == [D("5.00"), D("5.00")]  # no weights: equal split
    assert allocate(D("10.00"), []) == []


@pytest.mark.parametrize("total", ["0.01", "0.05", "999.99", "123456.78"])
def test_allocation_always_adds_up(total):
    weights = [1234, 1, 999_999, 70_001, 3]
    assert sum(allocate(D(total), weights)) == D(total)


def test_line_price_derives_the_missing_value():
    # AC-M06-3: 44 kg for Rs 8,800 -> Rs 200.00/kg
    assert line_price(44000, StockUnit.GRAMS, None, D("8800")) == (D("200.00"), D("8800"))
    assert line_price(60000, StockUnit.GRAMS, D("90"), None) == (D("90"), D("5400.00"))
    assert line_price(1250, StockUnit.GRAMS, D("180"), None) == (D("180"), D("225.00"))
    assert line_price(12, StockUnit.PIECES, D("45.50"), None) == (D("45.50"), D("546.00"))
    # both given: accepted within Rs 1
    assert line_price(1000, StockUnit.GRAMS, D("100"), D("100.90"))[1] == D("100.90")
    with pytest.raises(AmountMismatch) as exc:
        line_price(1000, StockUnit.GRAMS, D("100"), D("101.50"))
    assert exc.value.details["expected_amount"] == "100.00"


def test_landed_cost_matches_the_acceptance_criterion():
    # AC-M07-1: 60 kg at Rs 90 with Rs 600 allocated charges -> Rs 100.00/kg
    assert landed_unit_cost(D("5400.00"), D("600.00"), 60000, StockUnit.GRAMS) == D("100.0000")
    assert landed_unit_cost(D("546.00"), D("54.00"), 12, StockUnit.PIECES) == D("50.0000")
    assert landed_unit_cost(D("100.00"), D("0.00"), 3000, StockUnit.GRAMS) == D("33.3333")


def test_billing_units():
    assert billing_units(1500, StockUnit.GRAMS) == D("1.5")
    assert billing_units(7, StockUnit.PIECES) == D(7)


# ---------------------------------------------------------------- schemas


def _line(**overrides):
    return {"product": ULID, "quantity": 1000, "rate": "100", **overrides}


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"rate": None}, "rate"),  # neither rate nor amount
        ({"rate": "10.005"}, "rate"),  # more than 2 decimals
        ({"rate": "-1"}, "rate"),
        ({"quantity": 0}, "quantity"),
        ({"quantity": 2_000_001}, "quantity"),  # above 2,000 kg
        ({"quantity": "1000"}, "quantity"),  # strict integer grams
        ({"quantity": 1.5}, "quantity"),
        ({"product": "x"}, "product"),
        ({"amount": "1e12"}, "amount"),
    ],
)
def test_line_validation(overrides, field):
    with pytest.raises(ValidationError) as exc:
        PurchaseLineSchema().load(_line(**overrides))
    assert field in exc.value.messages


def test_other_expense_needs_a_description():
    with pytest.raises(ValidationError) as exc:
        ChargeSchema().load({"charge_type": "OTHER", "amount": "50"})
    assert "description" in exc.value.messages
    ok = ChargeSchema().load({"charge_type": "TRANSPORT", "amount": "500"})
    assert ok["amount"] == D("500")


def _purchase(**overrides):
    return {
        "client_txn_id": TXN,
        "source_type": "HARBOUR",
        "supplier_name": "Boat Kumaran",
        "items": [_line()],
        **overrides,
    }


def test_purchase_requires_supplier_lines_and_rejects_client_totals():
    data = PurchaseCreateSchema().load(_purchase())
    assert data["complete"] is False and data["charges"] == []
    for overrides, field in [
        ({"supplier_name": None}, "supplier"),
        ({"supplier": ULID}, "supplier"),  # both supplier and free-text name
        ({"items": []}, "items"),
        ({"items": [_line()] * 51}, "items"),
        ({"client_txn_id": "abc"}, "client_txn_id"),
        ({"source_type": "MARKET"}, "source_type"),
        ({"total_amount": "1.00"}, "total_amount"),
        ({"tenant_id": 1}, "tenant_id"),
    ]:
        with pytest.raises(ValidationError) as exc:
            PurchaseCreateSchema().load(_purchase(**overrides))
        assert field in exc.value.messages, (overrides, exc.value.messages)


def test_supplier_schema_normalises_phone():
    data = SupplierSchema().load({"name": "Kumaran", "phone": "098473 00001"})
    assert data["phone"] == "+919847300001" and data["supplier_type"] == "OTHER"
    with pytest.raises(ValidationError):
        SupplierSchema().load({"name": "Kumaran", "supplier_type": "FRIEND"})
