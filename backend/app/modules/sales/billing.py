"""Walk-in sale arithmetic (SRS BR-M11-1, CR-43). Pure functions, no database.

A counter line has no estimate and no tolerance: the fish is weighed in front of the
customer, so line = actual quantity x applied price + preparation charge.

* Weighed products (KG, PIECE_WEIGHED): ``quantity`` is the gross weight in grams; that is
  what leaves stock (CR-12). GROSS basis bills the gross weight; NET basis bills the
  cleaned weight ``net_g`` (required, <= gross). The cleaning loss is the customer's.
* Counted products (PIECE_FIXED, PACK): ``quantity`` is pieces / packs.
* A per-kg preparation charge is always on gross weight; per piece on the pieces.

The bill total is rounded half-up to whole rupees, and the rounding is its own line
(AC-M11-1, OQ-W5). Discounts are never silent: every price below the list price and
every bill discount carries who gave it and why (BR-M11-4).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.modules.catalog.models import BillingBasis, SaleUnit
from app.modules.pricing.billing import (
    PreparationTerms,
    paise,
    preparation_charge,
    rupees,
)
from app.modules.pricing.errors import NetExceedsGross, NetWeightRequired

HUNDRED = Decimal(100)
KG = Decimal(1000)


@dataclass(frozen=True)
class WalkinLine:
    quantity: int  # stock out: gross grams or pieces
    billed_qty: int  # grams (gross or net) or pieces the price applies to
    net_g: int | None
    pieces: int | None
    item_amount: Decimal
    prep_amount: Decimal

    @property
    def line_amount(self) -> Decimal:
        return self.item_amount + self.prep_amount


def walkin_line(
    *,
    sale_unit: str,
    billing_basis: str,
    unit_price: Decimal,
    prep: PreparationTerms,
    quantity: int,
    net_g: int | None = None,
    pieces: int | None = None,
) -> WalkinLine:
    if quantity <= 0:
        raise ValueError("quantity must be positive")
    if sale_unit in (SaleUnit.PIECE_FIXED, SaleUnit.PACK):
        item = paise(unit_price * quantity)
        return WalkinLine(
            quantity=quantity,
            billed_qty=quantity,
            net_g=None,
            pieces=quantity,
            item_amount=item,
            prep_amount=preparation_charge(prep, None, quantity),
        )
    if billing_basis == BillingBasis.NET:
        if net_g is None:
            raise NetWeightRequired()
        if net_g > quantity:
            raise NetExceedsGross(details={"gross_g": quantity, "net_g": net_g})
    elif net_g is not None and net_g > quantity:
        raise NetExceedsGross(details={"gross_g": quantity, "net_g": net_g})
    billed = net_g if billing_basis == BillingBasis.NET else quantity
    item = paise(unit_price * Decimal(billed) / KG)
    return WalkinLine(
        quantity=quantity,
        billed_qty=billed,
        net_g=net_g,
        pieces=pieces,
        item_amount=item,
        prep_amount=preparation_charge(prep, quantity, pieces),
    )


@dataclass(frozen=True)
class SaleTotals:
    items_amount: Decimal
    prep_amount: Decimal
    discount_amount: Decimal
    rounding_amount: Decimal
    total_amount: Decimal

    @property
    def subtotal(self) -> Decimal:
        return self.items_amount + self.prep_amount


def sale_totals(lines: list[WalkinLine], discount: Decimal = Decimal("0.00")) -> SaleTotals:
    items = sum((line.item_amount for line in lines), Decimal("0.00"))
    prep = sum((line.prep_amount for line in lines), Decimal("0.00"))
    if discount < 0 or discount > items + prep:
        raise ValueError("discount out of range")
    exact = items + prep - discount
    total = rupees(exact)
    return SaleTotals(
        items_amount=items,
        prep_amount=prep,
        discount_amount=paise(discount),
        rounding_amount=total - exact,
        total_amount=total,
    )


def discount_pct(original: Decimal, discounted: Decimal) -> Decimal:
    """How much below ``original`` ``discounted`` is, in percent (0 if not below)."""
    if original <= 0 or discounted >= original:
        return Decimal(0)
    return paise((original - discounted) * HUNDRED / original)


def financial_year(day: date) -> str:
    """Indian financial year (April-March): 2026-12-05 -> '2026-27'."""
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def receipt_number(period: str, number: int) -> str:
    """BR-M11-7: 'W/2026-27/000123'."""
    return f"W/{period}/{number:06d}"
