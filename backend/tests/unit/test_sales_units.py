"""Walk-in sale and credit rules that need no database: line pricing, totals, rounding,
receipt numbers, FIFO credit aging, overdue rules and request validation."""

from datetime import date
from decimal import Decimal

import pytest
from marshmallow import ValidationError

from app.modules.catalog.models import BillingBasis, SaleUnit
from app.modules.customers import credit_math
from app.modules.customers.schemas import (
    CreditSetupSchema,
    CustomerCreateSchema,
    CustomerUpdateSchema,
    RepaymentSchema,
)
from app.modules.pricing.billing import PreparationTerms
from app.modules.pricing.errors import NetExceedsGross, NetWeightRequired
from app.modules.pricing.models import ChargeType
from app.modules.sales import billing
from app.modules.sales.schemas import SaleCreateSchema

D = Decimal
ULID = "01JBZ3M5Q8W4E2R6T7Y9V0A1BP"
TXN = "8b0f4c3e-5a8d-4f8e-9c51-2b7f0d6e1a90"
CLEANED = PreparationTerms(
    style_code="CLEANED",
    charge_type=ChargeType.PER_KG_GROSS,
    charge_amount=D("20.00"),
    expected_yield_pct=D("70.00"),
    is_whole=False,
)
WHOLE = PreparationTerms(style_code="WHOLE")


def _line(price, qty, prep=CLEANED, sale_unit=SaleUnit.KG, basis=BillingBasis.GROSS, **kw):
    return billing.walkin_line(
        sale_unit=sale_unit,
        billing_basis=basis,
        unit_price=D(price),
        prep=prep,
        quantity=qty,
        **kw,
    )


# ---------------------------------------------------------------- lines and totals


def test_ac_m11_1_cleaned_mathi_with_rounding_line():
    """Mathi Rs 160/kg, cleaning Rs 20/kg, 1.520 kg -> 243.20 + 30.40 = 273.60 -> Rs 274."""
    line = _line("160.00", 1520)
    assert (line.item_amount, line.prep_amount, line.line_amount) == (
        D("243.20"),
        D("30.40"),
        D("273.60"),
    )
    assert line.quantity == 1520 and line.billed_qty == 1520
    totals = billing.sale_totals([line])
    assert totals.total_amount == 274
    assert totals.rounding_amount == D("0.40")


def test_bargained_price_from_the_srs_journey():
    """Rs 150/kg instead of 160: 1.520 x 150 + 30.40 = 258.40 -> Rs 258 (rounding -0.40)."""
    totals = billing.sale_totals([_line("150.00", 1520)])
    assert totals.subtotal == D("258.40")
    assert (totals.total_amount, totals.rounding_amount) == (258, D("-0.40"))
    assert billing.discount_pct(D(160), D(150)) == D("6.25")


def test_net_basis_bills_the_cleaned_weight_and_takes_gross_from_stock():
    line = _line("620.00", 950, prep=WHOLE, basis=BillingBasis.NET, net_g=515)
    assert line.quantity == 950  # stock out
    assert line.billed_qty == 515
    assert line.item_amount == D("319.30")
    with pytest.raises(NetWeightRequired):
        _line("620.00", 950, basis=BillingBasis.NET)
    with pytest.raises(NetExceedsGross):
        _line("620.00", 500, basis=BillingBasis.NET, net_g=501)


def test_counted_products_and_per_piece_charges():
    per_piece = PreparationTerms(
        style_code="CLEANED", charge_type=ChargeType.PER_PIECE, charge_amount=D("15")
    )
    crab = _line("180.00", 2, prep=per_piece, sale_unit=SaleUnit.PIECE_FIXED)
    assert (crab.item_amount, crab.prep_amount, crab.line_amount) == (D(360), D(30), D(390))
    karimeen = _line("560.00", 1120, prep=per_piece, sale_unit=SaleUnit.PIECE_WEIGHED, pieces=4)
    assert karimeen.item_amount == D("627.20") and karimeen.prep_amount == D("60.00")


def test_totals_with_bill_discount_and_several_lines():
    lines = [_line("160.00", 1520), _line("180.00", 2, prep=WHOLE, sale_unit=SaleUnit.PIECE_FIXED)]
    totals = billing.sale_totals(lines, D("33.60"))
    assert totals.items_amount == D("603.20") and totals.prep_amount == D("30.40")
    assert totals.discount_amount == D("33.60")
    assert totals.total_amount == 600 and totals.rounding_amount == 0
    with pytest.raises(ValueError):
        billing.sale_totals(lines, D("700"))


def test_discount_pct():
    assert billing.discount_pct(D(100), D(70)) == 30
    assert billing.discount_pct(D(100), D(100)) == 0
    assert billing.discount_pct(D(100), D(120)) == 0


@pytest.mark.parametrize(
    ("day", "period"),
    [
        (date(2026, 12, 5), "2026-27"),
        (date(2027, 3, 31), "2026-27"),
        (date(2027, 4, 1), "2027-28"),
        (date(2099, 6, 1), "2099-00"),
    ],
)
def test_financial_year(day, period):
    assert billing.financial_year(day) == period


def test_receipt_number_format():
    assert billing.receipt_number("2026-27", 123) == "W/2026-27/000123"


# ---------------------------------------------------------------- credit aging


def test_ac_m14_2_repayments_settle_the_oldest_sale_first():
    """Sales of Rs 5,000 (day 1) and Rs 3,000 (day 10), repayment Rs 6,000 -> Rs 2,000
    outstanding from day 10."""
    day1, day10 = date(2026, 11, 1), date(2026, 11, 10)
    out = credit_math.allocate(
        [credit_math.Charge(day10, D(3000)), credit_math.Charge(day1, D(5000))], D(6000)
    )
    assert out == [credit_math.Outstanding(day10, D(2000))]
    buckets = credit_math.aging(out, date(2026, 11, 20))
    assert buckets == {"0-7": 0, "8-30": D(2000), "31-60": 0, "60+": 0}


def test_aging_buckets_and_advances():
    today = date(2026, 12, 31)
    charges = [
        credit_math.Charge(today, D(100)),
        credit_math.Charge(date(2026, 12, 24), D(200)),  # 7 days
        credit_math.Charge(date(2026, 12, 1), D(300)),  # 30 days
        credit_math.Charge(date(2026, 11, 1), D(400)),  # 60 days
        credit_math.Charge(date(2026, 10, 1), D(500)),  # 91 days
    ]
    buckets = credit_math.aging(credit_math.allocate(charges, D(0)), today)
    assert buckets == {"0-7": D(300), "8-30": D(300), "31-60": D(400), "60+": D(500)}
    assert credit_math.allocate(charges, D(5000)) == []  # advance: nothing outstanding


@pytest.mark.parametrize(
    ("cycle_days", "grace", "today", "overdue"),
    [
        (7, 7, date(2026, 11, 15), False),  # due on day 15
        (7, 7, date(2026, 11, 16), True),
        (30, 7, date(2026, 12, 8), False),
        (None, 7, date(2030, 1, 1), False),  # no settlement cycle: never overdue
    ],
)
def test_overdue(cycle_days, grace, today, overdue):
    assert credit_math.is_overdue(date(2026, 11, 1), cycle_days, grace, today) is overdue


def test_nothing_unpaid_is_never_overdue():
    assert not credit_math.is_overdue(None, 7, 0, date(2030, 1, 1))


# ---------------------------------------------------------------- schemas


def _sale(**extra):
    body = {
        "client_txn_id": TXN,
        "lines": [{"product": ULID, "quantity": 1520}],
        "payments": [{"method": "CASH", "amount": "274"}],
    }
    body.update(extra)
    return body


def test_sale_schema_accepts_a_simple_sale():
    data = SaleCreateSchema().load(_sale())
    assert data["add_missing_stock"] is False and data["discount_amount"] == 0


@pytest.mark.parametrize(
    "extra",
    [
        {"client_txn_id": "not-a-uuid"},
        {"lines": []},
        {"lines": [{"product": ULID, "quantity": 1.5}]},
        {"lines": [{"product": ULID, "quantity": 0}]},
        {"lines": [{"product": ULID, "quantity": 100, "unit_price": "0"}]},
        {"payments": []},
        {"payments": [{"method": "CHEQUE", "amount": "274"}]},
        {"payments": [{"method": "CASH", "amount": "274.001"}]},
        {"payments": [{"method": "CASH", "amount": "0"}]},
        {"payments": [{"method": "CASH", "amount": "100"}, {"method": "CASH", "amount": "174"}]},
        {"payments": [{"method": "CASH", "amount": "274", "tendered": "200"}]},
        {"payments": [{"method": "UPI_DIRECT", "amount": "274", "tendered": "300"}]},
        {"payments": [{"method": "UPI_DIRECT", "amount": "274", "upi_utr": "12345"}]},
        {"payments": [{"method": "CASH", "amount": "274", "upi_utr": "123456789012"}]},
        {"payments": [{"method": "CREDIT", "amount": "274"}]},  # credit needs a customer
        {"discount_amount": "10"},  # needs a reason
    ],
)
def test_sale_schema_rejects(extra):
    with pytest.raises(ValidationError):
        SaleCreateSchema().load(_sale(**extra))


def test_customer_schemas():
    data = CustomerCreateSchema().load(
        {"name": "  Hotel   Sagara ", "phone": "98470 12345", "pincode": "682001"}
    )
    assert data["name"] == "Hotel Sagara" and data["phone"] == "+919847012345"
    assert data["customer_type"] == "HOUSEHOLD"
    for bad in (
        {"name": "A"},
        {"name": "Rajan", "phone": "12345"},
        {"name": "Rajan", "pincode": "012345"},
        {"name": "Rajan", "notes": "x" * 501},
        {"name": "Rajan", "customer_type": "VIP"},
        {"name": "Rajan", "tags": ["x" * 31]},
    ):
        with pytest.raises(ValidationError):
            CustomerCreateSchema().load(bad)
    with pytest.raises(ValidationError):
        CustomerUpdateSchema().load({})


def test_credit_schemas():
    CreditSetupSchema().load({"credit_limit": "20000", "settlement_cycle": "WEEKLY"})
    for bad in (
        {"credit_limit": "1000000.01"},
        {"credit_limit": "-1"},
        {"credit_limit": "1", "grace_days": 61},
    ):
        with pytest.raises(ValidationError):
            CreditSetupSchema().load(bad)
    RepaymentSchema().load(
        {"client_txn_id": TXN, "amount": "10000", "method": "UPI_DIRECT", "upi_utr": "123456789012"}
    )
    with pytest.raises(ValidationError):
        RepaymentSchema().load({"client_txn_id": TXN, "amount": "0", "method": "CASH"})
    with pytest.raises(ValidationError):
        RepaymentSchema().load({"client_txn_id": TXN, "amount": "10", "method": "CREDIT"})
