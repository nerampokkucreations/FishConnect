"""Daily prices (SRS M09, CR-25 to CR-28).

* A price is an immutable ``product_prices`` row; the product's current price is the latest
  one. Changing a price adds a row (who, when, old -> new, reason) and never edits one, so
  an order that recorded a price id keeps that price for ever (CR-27, AC-M09-2).
* Prices are validated here, not trusted from the client: > 0, <= PRICE_MAX, 2 decimals.
  A change of more than PRICE_CHANGE_CONFIRM_PCT % needs ``confirm_large_change`` and a
  reason (CR-28, AC-M09-3).
* Publishing = confirming today's price (CR-26). A product is published when today's
  confirmation exists, is not withdrawn and names the current price, so a later price
  change saved without publishing can never leave an old price showing online.
  Confirmations reset at the start of each business day (00:00 IST, BR-M09-1).
* Each product has its own price, so each size grade (Ayala small / medium / large) is
  priced separately.
* Setting a price equal to the current one adds no row, so retries are harmless.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from decimal import Decimal

from flask import current_app
from sqlalchemy import func, select

from app.core.errors import ValidationFailed
from app.core.time import utcnow
from app.extensions import db
from app.modules.auth.models import User
from app.modules.catalog.errors import ProductNotFound
from app.modules.catalog.models import Product
from app.modules.catalog.products import get_product
from app.modules.catalog.serializers import grade_label, products_payload, qty_out
from app.modules.inventory.common import audit, today_ist, users_brief
from app.modules.inventory.models import StockLevel
from app.modules.pricing.billing import PreparationTerms, PriceTerms, price_unit
from app.modules.pricing.errors import NoPrice, PriceChangeConfirmRequired, PriceInvalid
from app.modules.pricing.models import DailyPriceConfirmation, ProductPrice
from app.modules.stalls.serializers import IST, iso
from app.modules.stalls.services import get_stall
from app.modules.tenancy.access import TenantContext

PUBLISHED, UNPUBLISHED, NO_PRICE = "PUBLISHED", "UNPUBLISHED", "NO_PRICE"


def day_start_utc(day: date) -> datetime:
    """00:00 IST of ``day`` as naive UTC (the database's time zone)."""
    return datetime.combine(day, time(0), IST).astimezone(UTC).replace(tzinfo=None)


def change_pct(old: Decimal | None, new: Decimal) -> Decimal | None:
    if old is None or old == 0:
        return None
    return (abs(new - old) * 100 / old).quantize(Decimal("0.01"))


def money(value) -> str | None:
    return None if value is None else f"{value:.2f}"


# ---------------------------------------------------------------- read helpers


def confirmations(product_ids, day: date) -> dict[int, DailyPriceConfirmation]:
    ids = list(set(product_ids))
    if not ids:
        return {}
    return {
        c.product_id: c
        for c in db.session.execute(
            select(DailyPriceConfirmation).where(
                DailyPriceConfirmation.product_id.in_(ids),
                DailyPriceConfirmation.business_date == day,
            )
        ).scalars()
    }


def publication(product: Product, confirmation: DailyPriceConfirmation | None) -> str:
    if product.current_price_id is None:
        return NO_PRICE
    if (
        confirmation is not None
        and confirmation.withdrawn_at is None
        and confirmation.product_price_id == product.current_price_id
    ):
        return PUBLISHED
    return UNPUBLISHED


def is_published_today(product: Product) -> bool:
    found = db.session.get(DailyPriceConfirmation, (product.id, today_ist()))
    return publication(product, found) == PUBLISHED


def price_terms(product: Product, prep: PreparationTerms) -> PriceTerms:
    """The snapshot a new order line or sale stores (CR-42)."""
    if product.current_price_id is None:
        raise NoPrice(details={"product": product.public_id})
    return PriceTerms(
        product_id=product.id,
        price_id=product.current_price_id,
        unit_price=product.current_unit_price,
        sale_unit=product.sale_unit,
        billing_basis=product.billing_basis,
        approx_piece_weight_g=product.approx_piece_weight_g,
        preparation=prep,
    )


def price_at(product_id: int, when: datetime) -> ProductPrice | None:
    """The price that applied at a moment (for audits and disputes)."""
    return db.session.execute(
        select(ProductPrice)
        .where(ProductPrice.product_id == product_id, ProductPrice.effective_from <= when)
        .order_by(ProductPrice.effective_from.desc(), ProductPrice.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def _previous_day_prices(product_ids, day: date) -> dict[int, Decimal]:
    """The price each product had at the end of the previous business day."""
    ids = list(set(product_ids))
    if not ids:
        return {}
    latest = (
        select(func.max(ProductPrice.id).label("id"))
        .where(
            ProductPrice.product_id.in_(ids),
            ProductPrice.effective_from < day_start_utc(day),
        )
        .group_by(ProductPrice.product_id)
        .subquery()
    )
    return dict(
        db.session.execute(
            select(ProductPrice.product_id, ProductPrice.unit_price).join(
                latest, latest.c.id == ProductPrice.id
            )
        ).all()
    )


def _product_brief(product: Product, names: dict) -> dict:
    return {
        "id": product.public_id,
        "display_name": names[product.public_id]["display_name"],
        "size_grade": product.size_grade or None,
        "grade_label": grade_label(product.size_grade),
        "sale_unit": product.sale_unit,
        "billing_basis": product.billing_basis,
        "is_active": product.is_active,
        "show_online": product.show_online,
    }


def _board_rows(products: list[Product], day: date) -> list[dict]:
    names = {p["id"]: p for p in products_payload(products)}
    ids = [p.id for p in products]
    confirmed = confirmations(ids, day)
    yesterday = _previous_day_prices(ids, day)
    current_rows = {
        r.id: r
        for r in db.session.execute(
            select(ProductPrice).where(
                ProductPrice.id.in_([p.current_price_id for p in products if p.current_price_id])
            )
        ).scalars()
    }
    stock = (
        {
            lv.product_id: lv
            for lv in db.session.execute(
                select(StockLevel).where(StockLevel.product_id.in_(ids))
            ).scalars()
        }
        if ids
        else {}
    )
    users = users_brief(r.set_by for r in current_rows.values())
    rows = []
    for product in products:
        current = current_rows.get(product.current_price_id)
        confirmation = confirmed.get(product.id)
        status = publication(product, confirmation)
        level = stock.get(product.id)
        on_hand = level.on_hand_qty if level else 0
        rows.append(
            {
                "product": _product_brief(product, names),
                "price_unit": price_unit(product.sale_unit, product.billing_basis),
                "previous_day_price": money(yesterday.get(product.id)),
                "current_price": money(product.current_unit_price),
                "price_set_at": iso(current.effective_from) if current else None,
                "price_set_by": users.get(current.set_by) if current else None,
                "status": status,
                "published_at": iso(confirmation.confirmed_at) if status == PUBLISHED else None,
                "on_hand_qty": on_hand,
                "on_hand_display": qty_out(on_hand, product.stock_unit),
            }
        )
    return rows


def price_board(ctx: TenantContext) -> dict:
    """M09-F1: today's price board for every active product."""
    stall = get_stall(ctx)
    products = list(
        db.session.execute(
            select(Product)
            .where(
                Product.tenant_id == ctx.tenant_id,
                Product.stall_id == stall.id,
                Product.is_active.is_(True),
            )
            .order_by(Product.sort_order, Product.id)
        ).scalars()
    )
    day = today_ist()
    rows = _board_rows(products, day)
    counts = {PUBLISHED: 0, UNPUBLISHED: 0, NO_PRICE: 0}
    for row in rows:
        counts[row["status"]] += 1
    return {"date": day.isoformat(), "products": rows, "counts": counts}


# ---------------------------------------------------------------- write


def _locked_products(ctx: TenantContext, stall_id: int, public_ids: list[str]) -> list[Product]:
    """Lock the products (ascending id, a fixed lock order). Unknown or foreign ids -> 404."""
    found = list(
        db.session.execute(
            select(Product)
            .where(
                Product.tenant_id == ctx.tenant_id,
                Product.stall_id == stall_id,
                Product.public_id.in_(public_ids),
            )
            .order_by(Product.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
    )
    if len(found) != len(set(public_ids)):
        missing = sorted(set(public_ids) - {p.public_id for p in found})
        raise ProductNotFound(details={"products": missing})
    return found


def _confirm(ctx, actor: User, product: Product, day: date, now: datetime) -> None:
    row = db.session.get(DailyPriceConfirmation, (product.id, day))
    if row is None:
        db.session.add(
            DailyPriceConfirmation(
                product_id=product.id,
                business_date=day,
                tenant_id=ctx.tenant_id,
                stall_id=product.stall_id,
                product_price_id=product.current_price_id,
                confirmed_by=actor.id,
                confirmed_at=now,
            )
        )
    else:
        row.product_price_id = product.current_price_id
        row.confirmed_by = actor.id
        row.confirmed_at = now
        row.withdrawn_at = None
        row.withdrawn_by = None
    audit(
        ctx,
        actor,
        "price.published",
        "product",
        product,
        after={"business_date": day.isoformat(), "unit_price": money(product.current_unit_price)},
    )


def set_prices(ctx: TenantContext, actor: User, data: dict) -> dict:
    """Set or change prices of one or more products in one transaction: all of them are
    saved, or none (a single invalid price or unconfirmed big change stops the batch)."""
    stall = get_stall(ctx)
    items = data["items"]
    cap = Decimal(current_app.config["PRICE_MAX"])
    threshold = Decimal(current_app.config["PRICE_CHANGE_CONFIRM_PCT"])
    try:
        products = {
            p.public_id: p for p in _locked_products(ctx, stall.id, [i["product"] for i in items])
        }
        invalid, unconfirmed, missing_reason = [], [], {}
        for index, item in enumerate(items):
            product = products[item["product"]]
            price = item["unit_price"]
            if price <= 0 or price > cap:
                invalid.append({"product": product.public_id, "unit_price": money(price)})
                continue
            pct = change_pct(product.current_unit_price, price)
            if pct is not None and pct > threshold:
                if not item["confirm_large_change"]:
                    unconfirmed.append(
                        {
                            "product": product.public_id,
                            "previous_price": money(product.current_unit_price),
                            "new_price": money(price),
                            "change_pct": f"{pct:.2f}",
                        }
                    )
                elif not item.get("reason"):
                    missing_reason[f"items.{index}.reason"] = [
                        f"Give a reason for a change of more than {threshold:.0f}%."
                    ]
        if invalid:
            raise PriceInvalid(
                details={"maximum": money(cap), "minimum_exclusive": "0.00", "items": invalid}
            )
        if unconfirmed:
            raise PriceChangeConfirmRequired(details={"changes": unconfirmed})
        if missing_reason:
            raise ValidationFailed(details={"fields": missing_reason})

        now = utcnow()
        day = today_ist()
        changed = 0
        for item in items:
            product = products[item["product"]]
            price = item["unit_price"]
            if product.current_unit_price != price:
                row = ProductPrice(
                    tenant_id=ctx.tenant_id,
                    stall_id=stall.id,
                    product_id=product.id,
                    unit_price=price,
                    previous_price=product.current_unit_price,
                    effective_from=now,  # immediately, for new sales and orders (CR-27)
                    business_date=day,
                    reason=item.get("reason"),
                    set_by=actor.id,
                )
                db.session.add(row)
                db.session.flush()
                audit(
                    ctx,
                    actor,
                    "price.changed",
                    "product",
                    product,
                    reason=item.get("reason"),
                    before={"unit_price": money(product.current_unit_price)},
                    after={"unit_price": money(price), "price_id": row.public_id},
                )
                product.current_price_id = row.id
                product.current_unit_price = price
                changed += 1
            if data["publish"]:
                _confirm(ctx, actor, product, day, now)
        db.session.flush()
        rows = _board_rows(sorted(products.values(), key=lambda p: (p.sort_order, p.id)), day)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return {"changed": changed, "products": rows}


def publish(ctx: TenantContext, actor: User, data: dict) -> dict:
    """Confirm today's prices: the listed products, or every active product with a price
    that isn't published yet ("Confirm all unchanged", M09-F2)."""
    stall = get_stall(ctx)
    day = today_ist()
    try:
        if data.get("all_unchanged"):
            ids = [
                pid
                for (pid,) in db.session.execute(
                    select(Product.public_id).where(
                        Product.tenant_id == ctx.tenant_id,
                        Product.stall_id == stall.id,
                        Product.is_active.is_(True),
                    )
                )
            ]
        else:
            ids = list(dict.fromkeys(data["products"]))
        products = _locked_products(ctx, stall.id, ids) if ids else []
        confirmed = confirmations([p.id for p in products], day)
        now = utcnow()
        published, skipped = [], []
        for product in products:
            status = publication(product, confirmed.get(product.id))
            if status == NO_PRICE:
                skipped.append({"product": product.public_id, "reason": NO_PRICE})
            elif not product.is_active:
                skipped.append({"product": product.public_id, "reason": "PRODUCT_INACTIVE"})
            elif status == PUBLISHED:
                skipped.append({"product": product.public_id, "reason": "ALREADY_PUBLISHED"})
            else:
                _confirm(ctx, actor, product, day, now)
                published.append(product.public_id)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return {"date": day.isoformat(), "published": published, "skipped": skipped}


def unpublish(ctx: TenantContext, actor: User, data: dict) -> dict:
    """Take today's price off line for these products. The price history is untouched;
    walk-in can still sell at the current price (CR-26)."""
    stall = get_stall(ctx)
    day = today_ist()
    try:
        products = _locked_products(ctx, stall.id, list(dict.fromkeys(data["products"])))
        confirmed = confirmations([p.id for p in products], day)
        now = utcnow()
        withdrawn = []
        for product in products:
            row = confirmed.get(product.id)
            if row is not None and row.withdrawn_at is None:
                row.withdrawn_at = now
                row.withdrawn_by = actor.id
                withdrawn.append(product.public_id)
                audit(
                    ctx,
                    actor,
                    "price.unpublished",
                    "product",
                    product,
                    after={"business_date": day.isoformat()},
                )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return {"date": day.isoformat(), "unpublished": withdrawn}


def price_history(ctx: TenantContext, query: dict) -> dict:
    """M09-F5: who changed which price, when, old -> new, newest first."""
    stall = get_stall(ctx)
    stmt = select(ProductPrice).where(
        ProductPrice.tenant_id == ctx.tenant_id, ProductPrice.stall_id == stall.id
    )
    if query.get("product"):
        _, product = get_product(ctx, query["product"])
        stmt = stmt.where(ProductPrice.product_id == product.id)
    if query.get("date_from"):
        stmt = stmt.where(ProductPrice.business_date >= query["date_from"])
    if query.get("date_to"):
        stmt = stmt.where(ProductPrice.business_date <= query["date_to"])
    rows = list(
        db.session.execute(
            stmt.order_by(ProductPrice.id.desc()).limit(query["limit"] + 1).offset(query["offset"])
        ).scalars()
    )
    page = rows[: query["limit"]]
    products = (
        {
            p.id: p
            for p in db.session.execute(
                select(Product).where(Product.id.in_({r.product_id for r in page}))
            ).scalars()
        }
        if page
        else {}
    )
    names = {p["id"]: p for p in products_payload(list(products.values()))}
    users = users_brief(r.set_by for r in page)
    return {
        "history": [
            {
                "id": r.public_id,
                "product": _product_brief(products[r.product_id], names),
                "unit_price": money(r.unit_price),
                "previous_price": money(r.previous_price),
                "change_pct": money(change_pct(r.previous_price, r.unit_price)),
                "is_current": products[r.product_id].current_price_id == r.id,
                "effective_from": iso(r.effective_from),
                "business_date": r.business_date.isoformat(),
                "reason": r.reason,
                "set_by": users.get(r.set_by),
            }
            for r in page
        ],
        "has_more": len(rows) > query["limit"],
    }
