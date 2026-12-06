"""Line pricing, cleaning loss and the "never charge more than agreed" rule.

Pure functions (no database): the estimate shown before ordering, the approved maximum,
and the final bill from actual weights. The orders and walk-in modules call these with a
snapshot of the price and preparation terms taken when the line was created (CR-42), so a
later price or charge change can't touch an existing line.

Weights are integer grams, pieces are integers, money is Decimal rupees.

How cleaning loss works (SRS CR-09 to CR-12, BR-M10-3, BR-M10-7)
--------------------------------------------------------------
* Gross weight = the fish before preparation. Net weight = what the customer takes home
  after cleaning or cutting. Yield = net / gross. Cleaning loss = gross - net.
* GROSS billing basis (default): the customer orders and pays for gross weight.
  Take-home is shown as an estimate (gross x expected yield). The actual yield never
  changes the bill (AC-M10-4).
* NET billing basis: the customer orders and pays for net weight. The stall must cut
  net / expected yield of gross fish, which is what is reserved (AC-M10-2). At weighing
  both gross and net are required and net <= gross; the bill is actual net x price.
* Either way stock goes down by the gross weight, and the cleaning loss belongs to the
  customer's purchase: it is neither stall wastage nor stock (CR-12, BR-M10-7).
* A per-kg preparation charge is always on gross weight (BR-M10-1).

Estimated and final values are kept apart: ``LineEstimate`` comes from the requested
quantity and expected yield; ``LineFinal`` only from weights entered at weighing.
``settle`` compares the final total with the approved maximum the customer agreed to and
never returns a chargeable amount above it without the customer's approval (CR-39/40).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from app.modules.catalog.models import BillingBasis, SaleUnit
from app.modules.pricing.errors import (
    FinalQuantityAboveOrder,
    NetExceedsGross,
    NetWeightRequired,
    YieldOutOfExpectedRange,
)
from app.modules.pricing.models import ChargeType

CENT = Decimal("0.01")
RUPEE = Decimal(1)
HUNDRED = Decimal(100)
KG = Decimal(1000)


def paise(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def rupees(value: Decimal) -> Decimal:
    """round₹: totals are charged in whole rupees (CR-36)."""
    return value.quantize(RUPEE, rounding=ROUND_HALF_UP)


def _grams(value: Decimal) -> int:
    return int(value.quantize(RUPEE, rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class PreparationTerms:
    style_code: str | None = None  # None: the product has no preparation options
    charge_type: str = ChargeType.NONE
    charge_amount: Decimal = Decimal("0.00")
    expected_yield_pct: Decimal = HUNDRED
    is_whole: bool = True
    preparation_id: int | None = None


@dataclass(frozen=True)
class PriceTerms:
    """Everything a line's price depends on, snapshotted when the line is created."""

    product_id: int
    price_id: int
    unit_price: Decimal  # per kg (gross or net), per piece or per pack
    sale_unit: str
    billing_basis: str
    approx_piece_weight_g: int | None = None
    preparation: PreparationTerms = field(default_factory=PreparationTerms)

    @property
    def weighed(self) -> bool:
        return self.sale_unit in (SaleUnit.KG, SaleUnit.PIECE_WEIGHED)


def price_unit(sale_unit: str, billing_basis: str) -> str:
    """What the price is per (BR-M09-2); the UI always shows it."""
    if sale_unit == SaleUnit.PIECE_FIXED:
        return "PER_PIECE"
    if sale_unit == SaleUnit.PACK:
        return "PER_PACK"
    return "PER_KG_NET" if billing_basis == BillingBasis.NET else "PER_KG"


def preparation_charge(prep: PreparationTerms, gross_g: int | None, pieces: int | None) -> Decimal:
    if prep.charge_type == ChargeType.NONE:
        return Decimal("0.00")
    if prep.charge_type == ChargeType.PER_KG_GROSS:
        return paise(prep.charge_amount * Decimal(gross_g or 0) / KG)
    if prep.charge_type == ChargeType.PER_PIECE:
        return paise(prep.charge_amount * Decimal(pieces or 0))
    return paise(prep.charge_amount)  # FLAT_PER_LINE


# ---------------------------------------------------------------- estimate


@dataclass(frozen=True)
class LineEstimate:
    requested_qty: int  # as ordered: grams in the billing basis, or pieces
    billed_qty: int  # grams (gross or net) or pieces the price is applied to
    est_gross_g: int | None  # expected weight before preparation
    est_net_g: int | None  # expected take-home weight ("you receive ~")
    reserve_qty: int  # stock to hold: gross grams or pieces
    item_amount: Decimal
    prep_amount: Decimal
    line_amount: Decimal
    is_variable: bool  # weight-based: the final amount may differ (tolerance applies)


def estimate_line(terms: PriceTerms, requested_qty: int) -> LineEstimate:
    """CR-36 / CR-09 / CR-10 with the expected yield."""
    if requested_qty <= 0:
        raise ValueError("quantity must be positive")
    prep = terms.preparation
    yield_ratio = prep.expected_yield_pct / HUNDRED
    pieces = None
    if terms.sale_unit in (SaleUnit.PIECE_FIXED, SaleUnit.PACK):
        item = paise(terms.unit_price * requested_qty)
        charge = preparation_charge(prep, None, requested_qty)
        return LineEstimate(
            requested_qty=requested_qty,
            billed_qty=requested_qty,
            est_gross_g=None,
            est_net_g=None,
            reserve_qty=requested_qty,
            item_amount=item,
            prep_amount=charge,
            line_amount=item + charge,
            is_variable=False,
        )
    if terms.sale_unit == SaleUnit.PIECE_WEIGHED:
        pieces = requested_qty
        gross = requested_qty * (terms.approx_piece_weight_g or 0)
        net = _grams(Decimal(gross) * yield_ratio)
    elif terms.billing_basis == BillingBasis.NET:
        net = requested_qty
        gross = _grams(Decimal(requested_qty) / yield_ratio)  # AC-M10-2
    else:
        gross = requested_qty
        net = _grams(Decimal(requested_qty) * yield_ratio)
    billed = net if terms.billing_basis == BillingBasis.NET else gross
    item = paise(terms.unit_price * Decimal(billed) / KG)
    charge = preparation_charge(prep, gross, pieces)
    return LineEstimate(
        requested_qty=requested_qty,
        billed_qty=billed,
        est_gross_g=gross,
        est_net_g=net,
        reserve_qty=gross,
        item_amount=item,
        prep_amount=charge,
        line_amount=item + charge,
        is_variable=True,
    )


@dataclass(frozen=True)
class OrderEstimate:
    lines_amount: Decimal
    delivery_fee: Decimal
    total_estimate: Decimal
    tolerance_pct: Decimal
    approved_max: Decimal


def estimate_order(
    lines: list[LineEstimate], *, delivery_fee: Decimal, tolerance_pct: Decimal
) -> OrderEstimate:
    """CR-36 total estimate and CR-37 approved maximum: weighed lines get the tolerance,
    fixed-price lines and the delivery fee don't."""
    variable = sum((line.line_amount for line in lines if line.is_variable), Decimal(0))
    fixed = sum((line.line_amount for line in lines if not line.is_variable), Decimal(0))
    tol = Decimal(tolerance_pct)
    return OrderEstimate(
        lines_amount=variable + fixed,
        delivery_fee=delivery_fee,
        total_estimate=rupees(variable + fixed + delivery_fee),
        tolerance_pct=tol,
        approved_max=rupees(variable * (1 + tol / HUNDRED) + fixed + delivery_fee),
    )


# ---------------------------------------------------------------- final bill


@dataclass(frozen=True)
class LineFinal:
    billed_qty: int  # grams (gross or net) or pieces actually billed
    actual_gross_g: int | None
    actual_net_g: int | None
    actual_yield_pct: Decimal | None
    cleaning_loss_g: int | None  # gross - net: part of the customer's purchase
    stock_out_qty: int  # stock goes down by gross weight (CR-12) or pieces
    item_amount: Decimal
    prep_amount: Decimal
    line_amount: Decimal
    warnings: tuple[str, ...] = ()


def finalize_line(
    terms: PriceTerms,
    estimate: LineEstimate,
    *,
    actual_gross_g: int | None = None,
    actual_net_g: int | None = None,
    actual_pieces: int | None = None,
    yield_confirmed: bool = False,
    yield_warning_points: int = 15,
) -> LineFinal:
    """CR-38 with the snapshot price: actual weight x snapshot unit price + charge on the
    actual quantity. Validation per CR-11, BR-M10-4, BR-M10-5."""
    prep = terms.preparation
    if not terms.weighed:
        pieces = estimate.requested_qty if actual_pieces is None else actual_pieces
        if pieces < 0:
            raise ValueError("pieces must not be negative")
        if pieces > estimate.requested_qty:
            raise FinalQuantityAboveOrder(details={"ordered": estimate.requested_qty})
        item = paise(terms.unit_price * pieces)
        charge = preparation_charge(prep, None, pieces) if pieces else Decimal("0.00")
        return LineFinal(
            billed_qty=pieces,
            actual_gross_g=None,
            actual_net_g=None,
            actual_yield_pct=None,
            cleaning_loss_g=None,
            stock_out_qty=pieces,
            item_amount=item,
            prep_amount=charge,
            line_amount=item + charge,
        )

    if actual_gross_g is None or actual_gross_g <= 0:
        raise ValueError("actual gross weight is required")
    if terms.billing_basis == BillingBasis.NET and actual_net_g is None:
        raise NetWeightRequired()
    warnings: list[str] = []
    actual_yield = None
    loss = None
    if actual_net_g is not None:
        if actual_net_g <= 0:
            raise ValueError("actual net weight must be positive")
        if actual_net_g > actual_gross_g:
            raise NetExceedsGross(details={"gross_g": actual_gross_g, "net_g": actual_net_g})
        actual_yield = paise(Decimal(actual_net_g) * HUNDRED / Decimal(actual_gross_g))
        loss = actual_gross_g - actual_net_g
        off_by = abs(actual_yield - prep.expected_yield_pct)
        if not prep.is_whole and off_by > yield_warning_points:
            if not yield_confirmed:
                raise YieldOutOfExpectedRange(
                    details={
                        "actual_yield_pct": f"{actual_yield:.2f}",
                        "expected_yield_pct": f"{prep.expected_yield_pct:.2f}",
                    }
                )
            warnings.append("YIELD_OUT_OF_EXPECTED_RANGE")
    pieces = None
    if terms.sale_unit == SaleUnit.PIECE_WEIGHED:
        pieces = estimate.requested_qty if actual_pieces is None else actual_pieces
        if pieces > estimate.requested_qty:
            raise FinalQuantityAboveOrder(details={"ordered": estimate.requested_qty})
    billed = actual_net_g if terms.billing_basis == BillingBasis.NET else actual_gross_g
    item = paise(terms.unit_price * Decimal(billed) / KG)
    charge = preparation_charge(prep, actual_gross_g, pieces)
    return LineFinal(
        billed_qty=billed,
        actual_gross_g=actual_gross_g,
        actual_net_g=actual_net_g,
        actual_yield_pct=actual_yield,
        cleaning_loss_g=loss,
        stock_out_qty=actual_gross_g,
        item_amount=item,
        prep_amount=charge,
        line_amount=item + charge,
        warnings=tuple(warnings),
    )


@dataclass(frozen=True)
class Settlement:
    total_final: Decimal  # what the weights add up to
    approved_max: Decimal  # what the customer agreed to pay at most
    within_approval: bool
    excess: Decimal
    chargeable: Decimal  # never above approved_max unless the customer approved
    status: str  # AUTO_FINAL | NEEDS_DECISION | CUSTOMER_APPROVED
    options: tuple[str, ...] = ()


def settle(
    finals: list[LineFinal],
    *,
    delivery_fee: Decimal,
    approved_max: Decimal,
    customer_approved_amount: Decimal | None = None,
) -> Settlement:
    """CR-39 / CR-40. Within the approved maximum the bill finalizes automatically.
    Above it the stall must cap, adjust, or get the customer's approval (in the app or by
    phone): until then the chargeable amount stays at the approved maximum."""
    total = rupees(sum((f.line_amount for f in finals), Decimal(0)) + delivery_fee)
    if total <= approved_max:
        return Settlement(total, approved_max, True, Decimal(0), total, "AUTO_FINAL")
    excess = total - approved_max
    if customer_approved_amount is not None and customer_approved_amount >= total:
        return Settlement(total, approved_max, False, excess, total, "CUSTOMER_APPROVED")
    return Settlement(
        total,
        approved_max,
        False,
        excess,
        approved_max,
        "NEEDS_DECISION",
        ("CAP", "ADJUST", "REQUEST_APPROVAL", "PHONE_APPROVAL"),
    )
