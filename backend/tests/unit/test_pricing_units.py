"""Pricing and cleaning-loss rules that need no database: the SRS worked examples
(estimate, approved maximum, final bill and settlement), validation and schemas."""

from decimal import Decimal

import pytest
from marshmallow import ValidationError

from app.modules.catalog.models import BillingBasis, SaleUnit
from app.modules.pricing.billing import (
    PreparationTerms,
    PriceTerms,
    estimate_line,
    estimate_order,
    finalize_line,
    paise,
    preparation_charge,
    price_unit,
    rupees,
    settle,
)
from app.modules.pricing.errors import (
    FinalQuantityAboveOrder,
    NetExceedsGross,
    NetWeightRequired,
    YieldOutOfExpectedRange,
)
from app.modules.pricing.models import ChargeType
from app.modules.pricing.schemas import (
    EstimateSchema,
    OptionsSchema,
    PublishSchema,
    SetPricesSchema,
    StyleCreateSchema,
)

D = Decimal
ULID = "01JBZ3M5Q8W4E2R6T7Y9V0A1BP"
ULID2 = "01JBZ3M5Q8W4E2R6T7Y9V0A1BQ"
TOL = D(10)

CURRY_CUT = PreparationTerms(
    style_code="CURRY_CUT",
    charge_type=ChargeType.PER_KG_GROSS,
    charge_amount=D("30.00"),
    expected_yield_pct=D("65.00"),
    is_whole=False,
)
WHOLE = PreparationTerms(style_code="WHOLE", expected_yield_pct=D(100), is_whole=True)


def _terms(price, sale_unit=SaleUnit.KG, basis=BillingBasis.GROSS, prep=CURRY_CUT, piece_g=None):
    return PriceTerms(
        product_id=1,
        price_id=1,
        unit_price=D(price),
        sale_unit=sale_unit,
        billing_basis=basis,
        approx_piece_weight_g=piece_g,
        preparation=prep,
    )


# ---------------------------------------------------------------- example 1 (GROSS)


def _example1():
    terms = _terms("240.00")
    est = estimate_line(terms, 1000)
    order = estimate_order([est], delivery_fee=D("30.00"), tolerance_pct=TOL)
    return terms, est, order


def test_example1_estimate_and_approved_maximum():
    _, est, order = _example1()
    assert (est.item_amount, est.prep_amount, est.line_amount) == (D("240.00"), D("30.00"), 270)
    assert est.est_gross_g == 1000 and est.est_net_g == 650  # "you receive ~650 g"
    assert est.reserve_qty == 1000 and est.billed_qty == 1000 and est.is_variable
    assert order.total_estimate == 300
    assert order.approved_max == 327  # 270 x 1.10 + 30 (delivery has no tolerance)


@pytest.mark.parametrize(
    ("gross", "total", "status", "chargeable"),
    [
        (1060, 316, "AUTO_FINAL", 316),  # 1a: within the maximum
        (1180, 349, "NEEDS_DECISION", 327),  # 1b: 348.60 -> never above 327 silently
        (940, 284, "AUTO_FINAL", 284),  # 1c: lighter fish, lower bill
    ],
)
def test_example1_final_bills(gross, total, status, chargeable):
    terms, est, order = _example1()
    final = finalize_line(terms, est, actual_gross_g=gross)
    result = settle([final], delivery_fee=D("30.00"), approved_max=order.approved_max)
    assert result.total_final == total
    assert result.status == status
    assert result.chargeable == chargeable
    assert result.chargeable <= order.approved_max
    if status == "NEEDS_DECISION":
        assert result.options == ("CAP", "ADJUST", "REQUEST_APPROVAL", "PHONE_APPROVAL")
        assert result.excess == total - order.approved_max


def test_customer_approval_allows_the_higher_total():
    terms, est, order = _example1()
    final = finalize_line(terms, est, actual_gross_g=1180)
    result = settle(
        [final],
        delivery_fee=D("30.00"),
        approved_max=order.approved_max,
        customer_approved_amount=D(349),
    )
    assert (result.status, result.chargeable) == ("CUSTOMER_APPROVED", 349)
    # An approval for less than the new total is not enough.
    short = settle(
        [final],
        delivery_fee=D("30.00"),
        approved_max=order.approved_max,
        customer_approved_amount=D(340),
    )
    assert (short.status, short.chargeable) == ("NEEDS_DECISION", 327)


def test_gross_basis_actual_yield_never_changes_the_bill():
    """AC-M10-4: 58% actual vs 65% expected on a GROSS product - same bill."""
    terms, est, _ = _example1()
    final = finalize_line(terms, est, actual_gross_g=1000, actual_net_g=580)
    assert final.line_amount == est.line_amount == D("270.00")
    assert final.actual_yield_pct == D("58.00")
    assert final.cleaning_loss_g == 420
    assert final.stock_out_qty == 1000  # stock goes down by gross (CR-12)
    assert final.warnings == ()


def test_estimated_and_final_values_are_separate():
    terms, est, _ = _example1()
    final = finalize_line(terms, est, actual_gross_g=1060, actual_net_g=700)
    assert (est.est_gross_g, est.est_net_g, est.line_amount) == (1000, 650, D("270.00"))
    assert (final.actual_gross_g, final.actual_net_g) == (1060, 700)
    assert final.line_amount == D("286.20")


# ---------------------------------------------------------------- example 2 (NET)


PRAWN_CLEANED = PreparationTerms(
    style_code="CLEANED", expected_yield_pct=D("55.00"), is_whole=False
)


def test_example2_net_basis_reserves_gross_and_bills_net():
    terms = _terms("620.00", basis=BillingBasis.NET, prep=PRAWN_CLEANED)
    est = estimate_line(terms, 500)
    assert est.est_net_g == 500 and est.billed_qty == 500
    assert est.est_gross_g == 909 and est.reserve_qty == 909  # AC-M10-2: 0.5 / 0.55
    assert est.line_amount == D("310.00")
    final = finalize_line(terms, est, actual_gross_g=950, actual_net_g=515)
    assert final.billed_qty == 515
    assert final.line_amount == D("319.30")
    assert final.stock_out_qty == 950
    assert final.cleaning_loss_g == 435
    assert final.actual_yield_pct == D("54.21")


def test_net_basis_requires_net_weight_not_above_gross():
    terms = _terms("620.00", basis=BillingBasis.NET, prep=PRAWN_CLEANED)
    est = estimate_line(terms, 500)
    with pytest.raises(NetWeightRequired):
        finalize_line(terms, est, actual_gross_g=950)
    with pytest.raises(NetExceedsGross):
        finalize_line(terms, est, actual_gross_g=500, actual_net_g=501)
    with pytest.raises(ValueError):
        finalize_line(terms, est, actual_gross_g=0, actual_net_g=0)


def test_yield_far_from_expected_needs_confirmation():
    """BR-M10-5: more than 15 points off -> confirm, then a warning is kept."""
    terms, est, _ = _example1()
    with pytest.raises(YieldOutOfExpectedRange) as info:
        finalize_line(terms, est, actual_gross_g=1000, actual_net_g=400)
    assert info.value.details["actual_yield_pct"] == "40.00"
    final = finalize_line(terms, est, actual_gross_g=1000, actual_net_g=400, yield_confirmed=True)
    assert final.warnings == ("YIELD_OUT_OF_EXPECTED_RANGE",)
    assert final.line_amount == est.line_amount  # still GROSS: same bill
    # Exactly 15 points off is still within range.
    ok = finalize_line(terms, est, actual_gross_g=1000, actual_net_g=500)
    assert ok.warnings == ()
    # The threshold comes from configuration.
    with pytest.raises(YieldOutOfExpectedRange):
        finalize_line(terms, est, actual_gross_g=1000, actual_net_g=590, yield_warning_points=5)


def test_whole_fish_has_no_yield_warning():
    terms = _terms("240.00", prep=WHOLE)
    est = estimate_line(terms, 1000)
    assert est.est_net_g == 1000 and est.prep_amount == 0
    final = finalize_line(terms, est, actual_gross_g=1000, actual_net_g=600)
    assert final.warnings == ()


# ---------------------------------------------------------------- examples 3 and 4 (pieces)


def test_example3_piece_weighed_with_per_piece_charge():
    fry_cut = PreparationTerms(
        style_code="FRY_CUT",
        charge_type=ChargeType.PER_PIECE,
        charge_amount=D("10.00"),
        expected_yield_pct=D("80.00"),
        is_whole=False,
    )
    terms = _terms("560.00", sale_unit=SaleUnit.PIECE_WEIGHED, prep=fry_cut, piece_g=250)
    est = estimate_line(terms, 4)
    assert est.est_gross_g == 1000 and est.reserve_qty == 1000
    assert (est.item_amount, est.prep_amount, est.line_amount) == (D("560.00"), 40, D("600.00"))
    order = estimate_order([est], delivery_fee=D(0), tolerance_pct=TOL)
    assert (order.total_estimate, order.approved_max) == (600, 660)
    final = finalize_line(terms, est, actual_gross_g=1120)
    assert final.line_amount == D("667.20")
    result = settle([final], delivery_fee=D(0), approved_max=order.approved_max)
    assert (result.status, result.chargeable) == ("NEEDS_DECISION", 660)
    with pytest.raises(FinalQuantityAboveOrder):
        finalize_line(terms, est, actual_gross_g=1500, actual_pieces=5)


def test_example4_fixed_piece_price_has_no_tolerance():
    terms = _terms("180.00", sale_unit=SaleUnit.PIECE_FIXED, prep=WHOLE)
    est = estimate_line(terms, 2)
    assert est.line_amount == D("360.00") and not est.is_variable
    assert est.est_gross_g is None and est.reserve_qty == 2
    order = estimate_order([est], delivery_fee=D(0), tolerance_pct=TOL)
    assert order.total_estimate == order.approved_max == 360
    final = finalize_line(terms, est)
    assert final.line_amount == D("360.00") and final.stock_out_qty == 2
    fewer = finalize_line(terms, est, actual_pieces=1)
    assert fewer.line_amount == D("180.00")
    with pytest.raises(FinalQuantityAboveOrder):
        finalize_line(terms, est, actual_pieces=3)


def test_mixed_order_tolerance_applies_only_to_weighed_lines():
    curry = estimate_line(_terms("240.00"), 1000)  # 270, variable
    crab = estimate_line(_terms("180.00", sale_unit=SaleUnit.PIECE_FIXED, prep=WHOLE), 2)
    order = estimate_order([curry, crab], delivery_fee=D("30.00"), tolerance_pct=TOL)
    assert order.total_estimate == 660
    assert order.approved_max == 687  # 297 + 360 + 30


# ---------------------------------------------------------------- helpers


def test_rounding_is_half_up():
    assert paise(D("0.005")) == D("0.01")
    assert rupees(D("326.50")) == 327
    assert rupees(D("326.49")) == 326


def test_preparation_charges():
    flat = PreparationTerms(charge_type=ChargeType.FLAT_PER_LINE, charge_amount=D("25.00"))
    per_kg = PreparationTerms(charge_type=ChargeType.PER_KG_GROSS, charge_amount=D("30.00"))
    assert preparation_charge(flat, 3000, None) == D("25.00")
    assert preparation_charge(per_kg, 1060, None) == D("31.80")
    assert preparation_charge(PreparationTerms(), 1000, 4) == 0


@pytest.mark.parametrize(
    ("sale_unit", "basis", "expected"),
    [
        (SaleUnit.KG, BillingBasis.GROSS, "PER_KG"),
        (SaleUnit.KG, BillingBasis.NET, "PER_KG_NET"),
        (SaleUnit.PIECE_WEIGHED, BillingBasis.GROSS, "PER_KG"),
        (SaleUnit.PIECE_FIXED, BillingBasis.GROSS, "PER_PIECE"),
        (SaleUnit.PACK, BillingBasis.GROSS, "PER_PACK"),
    ],
)
def test_price_unit(sale_unit, basis, expected):
    assert price_unit(sale_unit, basis) == expected


# ---------------------------------------------------------------- schemas


def _option(style, default=False, **extra):
    return {"style": style, "charge_type": "NONE", "is_default": default, **extra}


def test_options_need_exactly_one_default_and_unique_styles():
    OptionsSchema().load({"options": [_option("WHOLE", True), _option("CLEANED")]})
    OptionsSchema().load({"options": []})
    for options in (
        [_option("WHOLE"), _option("CLEANED")],
        [_option("WHOLE", True), _option("CLEANED", True)],
        [_option("WHOLE", True), _option("WHOLE")],
    ):
        with pytest.raises(ValidationError):
            OptionsSchema().load({"options": options})


@pytest.mark.parametrize(
    "option",
    [
        _option("CLEANED", True, charge_amount="10.00"),  # NONE with an amount
        _option("CLEANED", True, charge_type="PER_KG_GROSS", charge_amount="-1"),
        _option("CLEANED", True, expected_yield_pct="19.99"),
        _option("CLEANED", True, expected_yield_pct="100.01"),
        _option("CLEANED", True, available_online=False, available_walkin=False),
        _option("CLEANED", True, charge_type="PER_GRAM"),
    ],
)
def test_option_validation(option):
    with pytest.raises(ValidationError):
        OptionsSchema().load({"options": [option]})


def test_style_yield_rules():
    base = {"code": "CURRY_CUT", "name_en": "Curry cut", "name_ml": "കറി കട്ട്"}
    StyleCreateSchema().load({**base, "default_yield_pct": "65"})
    StyleCreateSchema().load({**base, "is_whole": True})
    with pytest.raises(ValidationError):
        StyleCreateSchema().load(base)  # a cut needs its typical yield
    with pytest.raises(ValidationError):
        StyleCreateSchema().load({**base, "is_whole": True, "default_yield_pct": "90"})


@pytest.mark.parametrize("price", ["240.001", "-5", "abc", True, "100000.01"])
def test_prices_are_validated(price):
    with pytest.raises(ValidationError):
        SetPricesSchema().load({"items": [{"product": ULID, "unit_price": price}]})


def test_price_items_are_unique_and_publish_by_default():
    data = SetPricesSchema().load({"items": [{"product": ULID, "unit_price": "240"}]})
    assert data["publish"] is True and data["items"][0]["unit_price"] == D(240)
    with pytest.raises(ValidationError):
        SetPricesSchema().load(
            {"items": [{"product": ULID, "unit_price": 1}, {"product": ULID, "unit_price": 2}]}
        )


def test_publish_takes_products_or_all_unchanged():
    PublishSchema().load({"products": [ULID, ULID2]})
    PublishSchema().load({"all_unchanged": True})
    for body in ({}, {"products": [ULID], "all_unchanged": True}):
        with pytest.raises(ValidationError):
            PublishSchema().load(body)


def test_estimate_lines_need_whole_quantities_and_short_notes():
    line = {"product": ULID, "quantity": 1000, "note": "Keep the head"}
    EstimateSchema().load({"lines": [line]})
    for bad in ({"quantity": 1.5}, {"quantity": "1000"}, {"quantity": 0}, {"note": "x" * 201}):
        with pytest.raises(ValidationError):
            EstimateSchema().load({"lines": [{**line, **bad}]})
