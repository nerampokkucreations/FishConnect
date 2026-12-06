"""Estimates: "you pay / you receive" before an order or sale (SRS M10-F3, CR-36/37).

* ONLINE (customers, public): only products that are active, shown online and published
  today; only preparations offered online. The response carries the approved maximum the
  customer is asked to accept and the snapshot an order line will store.
* WALKIN (staff counter preview): the current price even if not confirmed today, with a
  warning (CR-26, BR-M11-2); only preparations offered at the counter.

No silent increase (CR-27, AC-M09-4): when a line says what price or charge the customer
last saw and it has changed, the estimate is refused with PRICE_CHANGED_DURING_CHECKOUT
(old -> new) until the customer acknowledges it.
"""

from __future__ import annotations

from decimal import Decimal

from flask import current_app
from sqlalchemy import select

from app.extensions import db
from app.modules.catalog.models import Product, SaleUnit
from app.modules.catalog.serializers import grams_out, products_payload, qty_out
from app.modules.inventory.models import StockLevel
from app.modules.inventory.reservations import online_available
from app.modules.pricing import preparations, prices
from app.modules.pricing.billing import estimate_line, estimate_order, price_unit
from app.modules.pricing.errors import (
    PriceChangedDuringCheckout,
    ProductNotAvailable,
    QuantityInvalid,
)
from app.modules.pricing.models import ProductPrice
from app.modules.pricing.styles import style_brief, style_texts
from app.modules.stalls.models import Stall

ONLINE, WALKIN = "ONLINE", "WALKIN"


def tolerance_pct() -> Decimal:
    cfg = current_app.config
    return Decimal(min(cfg["BILL_TOLERANCE_PCT"], cfg["BILL_TOLERANCE_MAX_PCT"]))


def _check_quantity(product: Product, qty: int, channel: str) -> None:
    """Online orders follow the product's minimum, step and maximum (SRS M04). At the
    counter the fish is weighed, so any positive weight is fine."""
    if channel == WALKIN or product.sale_unit == SaleUnit.PIECE_WEIGHED:
        return  # PIECE_WEIGHED is ordered in whole pieces; any count >= 1
    unit = product.stock_unit
    problems = []
    if qty < product.min_qty:
        problems.append(f"At least {qty_out(product.min_qty, unit)}.")
    if qty % product.qty_step:
        problems.append(f"In steps of {qty_out(product.qty_step, unit)}.")
    if product.max_qty_per_order and qty > product.max_qty_per_order:
        problems.append(f"At most {qty_out(product.max_qty_per_order, unit)}.")
    if problems:
        raise QuantityInvalid(
            details={
                "product": product.public_id,
                "min_qty": product.min_qty,
                "qty_step": product.qty_step,
                "max_qty_per_order": product.max_qty_per_order,
                "problems": problems,
            }
        )


def _products(stall: Stall, public_ids: list[str]) -> dict[str, Product]:
    return {
        p.public_id: p
        for p in db.session.execute(
            select(Product).where(
                Product.tenant_id == stall.tenant_id,
                Product.stall_id == stall.id,
                Product.public_id.in_(public_ids),
            )
        ).scalars()
    }


def estimate(stall: Stall, data: dict, *, channel: str) -> dict:
    lines = data["lines"]
    products = _products(stall, list({line["product"] for line in lines}))
    names = {p["id"]: p for p in products_payload(list(products.values()))}
    price_rows = {
        r.id: r
        for r in db.session.execute(
            select(ProductPrice).where(
                ProductPrice.id.in_(
                    [p.current_price_id for p in products.values() if p.current_price_id]
                )
            )
        ).scalars()
    }
    levels = (
        {
            lv.product_id: lv
            for lv in db.session.execute(
                select(StockLevel).where(
                    StockLevel.product_id.in_([p.id for p in products.values()])
                )
            ).scalars()
        }
        if products
        else {}
    )

    out, estimates, changes, warnings = [], [], [], []
    for index, line in enumerate(lines):
        product = products.get(line["product"])
        if product is None or not product.is_active:
            raise ProductNotAvailable(details={"line": index, "product": line["product"]})
        if channel == ONLINE and (
            not product.show_online or not prices.is_published_today(product)
        ):
            raise ProductNotAvailable(details={"line": index, "product": product.public_id})
        if channel == WALKIN and not product.sell_walkin:
            raise ProductNotAvailable(details={"line": index, "product": product.public_id})
        _check_quantity(product, line["quantity"], channel)
        prep, _, style = preparations.resolve_terms(product, line["preparation"], channel=channel)
        terms = prices.price_terms(product, prep)
        result = estimate_line(terms, line["quantity"])
        estimates.append(result)

        seen_price, seen_charge = line.get("seen_unit_price"), line.get("seen_charge_amount")
        if seen_price is not None and seen_price != terms.unit_price:
            changes.append(
                {
                    "line": index,
                    "product": product.public_id,
                    "field": "unit_price",
                    "old": f"{seen_price:.2f}",
                    "new": f"{terms.unit_price:.2f}",
                }
            )
        if seen_charge is not None and seen_charge != prep.charge_amount:
            changes.append(
                {
                    "line": index,
                    "product": product.public_id,
                    "field": "charge_amount",
                    "old": f"{seen_charge:.2f}",
                    "new": f"{prep.charge_amount:.2f}",
                }
            )
        if channel == WALKIN and not prices.is_published_today(product):
            warnings.append({"line": index, "code": "PRICE_NOT_CONFIRMED_TODAY"})
        available = (
            online_available(levels.get(product.id))
            if channel == ONLINE
            else (levels[product.id].on_hand_qty if product.id in levels else 0)
        )
        unit = product.stock_unit
        texts = style_texts([style.id]) if style else {}
        out.append(
            {
                "product": {
                    "id": product.public_id,
                    "display_name": names[product.public_id]["display_name"],
                    "grade_label": names[product.public_id]["grade_label"],
                },
                "preparation": {
                    **(style_brief(style, texts) if style else {"code": None}),
                    "charge_type": prep.charge_type,
                    "charge_amount": f"{prep.charge_amount:.2f}",
                    "expected_yield_pct": f"{prep.expected_yield_pct:.2f}",
                },
                "note": line.get("note"),
                "billing_basis": product.billing_basis,
                "price_unit": price_unit(product.sale_unit, product.billing_basis),
                "unit_price": f"{terms.unit_price:.2f}",
                "requested_qty": result.requested_qty,
                "billed_qty": result.billed_qty,
                "estimated_gross_kg": grams_out(result.est_gross_g),
                "you_receive_kg": grams_out(result.est_net_g),
                "reserve_qty": result.reserve_qty,
                "reserve_display": qty_out(result.reserve_qty, unit),
                "item_amount": f"{result.item_amount:.2f}",
                "preparation_amount": f"{result.prep_amount:.2f}",
                "line_amount": f"{result.line_amount:.2f}",
                "is_estimate": result.is_variable,
                "enough_stock": available >= result.reserve_qty,
                "snapshot": {
                    "price_id": price_rows[terms.price_id].public_id,
                    "unit_price": f"{terms.unit_price:.2f}",
                    "sale_unit": terms.sale_unit,
                    "billing_basis": terms.billing_basis,
                    "approx_piece_weight_g": terms.approx_piece_weight_g,
                    "preparation_style": prep.style_code,
                    "charge_type": prep.charge_type,
                    "charge_amount": f"{prep.charge_amount:.2f}",
                    "expected_yield_pct": f"{prep.expected_yield_pct:.2f}",
                },
            }
        )

    if changes and not data["acknowledge_price_change"]:
        raise PriceChangedDuringCheckout(details={"changes": changes})
    tol = tolerance_pct()
    order = estimate_order(estimates, delivery_fee=Decimal("0.00"), tolerance_pct=tol)
    return {
        "channel": channel,
        "lines": out,
        "lines_amount": f"{order.lines_amount:.2f}",
        "delivery_fee": None,  # added by the orders module from the delivery address
        "total_estimate": f"{order.total_estimate:.0f}",
        "tolerance_pct": f"{order.tolerance_pct:.0f}",
        "approved_max": f"{order.approved_max:.0f}",
        "price_changes": changes,
        "warnings": warnings,
    }


def public_price_list(stall: Stall) -> dict:
    """What customers see (AC-M09-1): active, online products published today, with their
    online preparation options. Unconfirmed products are not listed."""
    products = list(
        db.session.execute(
            select(Product)
            .where(
                Product.tenant_id == stall.tenant_id,
                Product.stall_id == stall.id,
                Product.is_active.is_(True),
                Product.show_online.is_(True),
                Product.current_price_id.is_not(None),
            )
            .order_by(Product.sort_order, Product.id)
        ).scalars()
    )
    day = prices.today_ist()
    confirmed = prices.confirmations([p.id for p in products], day)
    products = [
        p for p in products if prices.publication(p, confirmed.get(p.id)) == prices.PUBLISHED
    ]
    payloads = {p["id"]: p for p in products_payload(products)}
    options = preparations.options_for([p.id for p in products])
    texts = style_texts(s.id for pairs in options.values() for _, s in pairs)
    levels = (
        {
            lv.product_id: lv
            for lv in db.session.execute(
                select(StockLevel).where(StockLevel.product_id.in_([p.id for p in products]))
            ).scalars()
        }
        if products
        else {}
    )
    items = []
    for product in products:
        payload = payloads[product.public_id]
        available = online_available(levels.get(product.id))
        items.append(
            {
                "id": product.public_id,
                "display_name": payload["display_name"],
                "grade_label": payload["grade_label"],
                "species": payload["species"],
                "image_url": payload["image_url"],
                "sale_unit": product.sale_unit,
                "billing_basis": product.billing_basis,
                "price_unit": price_unit(product.sale_unit, product.billing_basis),
                "unit_price": f"{product.current_unit_price:.2f}",
                "min_qty": product.min_qty,
                "qty_step": product.qty_step,
                "max_qty_per_order": product.max_qty_per_order,
                "approx_piece_weight_g": product.approx_piece_weight_g,
                "sold_out_online": available < product.min_qty,
                "preparations": [
                    {
                        **style_brief(style, texts),
                        "charge_type": option.charge_type,
                        "charge_amount": f"{option.charge_amount:.2f}",
                        "expected_yield_pct": f"{option.expected_yield_pct:.2f}",
                        "is_default": option.is_default,
                    }
                    for option, style in options[product.id]
                    if option.available_online
                ],
            }
        )
    return {"date": day.isoformat(), "products": items}
