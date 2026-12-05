"""Manual stock adjustments (SRS M08-F5) and wastage / damage (M17, CR-15).

Each request is one atomic transaction: the document row (adjustment or wastage entry),
its batches and movements, the stock-level update and the audit entry are all saved, or
none are. Stock out is FIFO and refused with INSUFFICIENT_STOCK rather than ever going
below zero.

Idempotency (DATABASE_DESIGN §6.3): ``client_txn_id`` is unique per stall. Repeating a
request returns the first result (200) without posting again, even when the repeats
race each other; reusing the key for a different request is refused.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.time import utcnow
from app.extensions import db
from app.modules.auth.models import User
from app.modules.catalog.models import Product
from app.modules.catalog.products import get_product
from app.modules.catalog.serializers import qty_out
from app.modules.inventory import ledger
from app.modules.inventory.common import audit, cost_out, money_out, today_ist, users_brief
from app.modules.inventory.errors import (
    AdjustmentNotFound,
    IdempotencyKeyReused,
    InsufficientStock,
    StockConflict,
    WastageNotFound,
)
from app.modules.inventory.models import (
    BatchOrigin,
    MovementType,
    StockAdjustment,
    StockLevel,
    WastageEntry,
)
from app.modules.inventory.stock import _brief, _names, _products_by_id, level_numbers
from app.modules.inventory.stock import stock_warnings as _warnings
from app.modules.inventory.tx import atomic
from app.modules.stalls.services import get_stall
from app.modules.tenancy.access import TenantContext


def _insufficient(exc: ledger.InsufficientStockError, product: Product) -> InsufficientStock:
    unit = product.stock_unit
    return InsufficientStock(
        details={
            "available_qty": exc.available,
            "available_display": qty_out(exc.available, unit),
            "requested_qty": exc.requested,
        }
    )


def _post(
    ctx: TenantContext,
    model,
    data: dict,
    product: Product,
    same_request: Callable[[Any], bool],
    work: Callable[[], Any],
):
    """Run ``work`` atomically; replay the stored document on a repeated client_txn_id."""
    stall_id = product.stall_id

    def existing():
        return db.session.execute(
            select(model).where(
                model.tenant_id == ctx.tenant_id,
                model.stall_id == stall_id,
                model.client_txn_id == data["client_txn_id"],
            )
        ).scalar_one_or_none()

    def replay(found):
        if not same_request(found):
            raise IdempotencyKeyReused()
        return found, False

    found = existing()
    if found is not None:
        return replay(found)
    try:
        return atomic(work), True
    except ledger.InsufficientStockError as exc:
        raise _insufficient(exc, product) from exc
    except ledger.StockPostingError as exc:
        raise StockConflict() from exc
    except IntegrityError:
        found = existing()  # a concurrent repeat of this request won the race
        if found is not None:
            return replay(found)
        raise StockConflict() from None


def _posting(ctx: TenantContext, product: Product, actor: User) -> ledger.Posting:
    return ledger.Posting(
        tenant_id=ctx.tenant_id,
        stall_id=product.stall_id,
        product_id=product.id,
        actor_id=actor.id,
        business_date=today_ist(),
    )


def _stock_after(product: Product) -> tuple[dict, list[dict]]:
    level = db.session.get(StockLevel, product.id)
    return level_numbers(product, level), _warnings(product, level)


# ---------------------------------------------------------------- adjustments


def create_adjustment(ctx: TenantContext, actor: User, data: dict) -> tuple[dict, bool]:
    _, product = get_product(ctx, data["product"])
    sign = 1 if data["direction"] == "IN" else -1
    delta = sign * data["quantity"]

    def same(found: StockAdjustment) -> bool:
        return (found.product_id, found.qty_delta, found.reason_code) == (
            product.id,
            delta,
            data["reason_code"],
        )

    def work() -> StockAdjustment:
        posting = _posting(ctx, product, actor)
        adjustment = StockAdjustment(
            tenant_id=ctx.tenant_id,
            stall_id=product.stall_id,
            product_id=product.id,
            qty_delta=delta,
            reason_code=data["reason_code"],
            note=data.get("note"),
            unit_cost=data.get("unit_cost"),
            business_date=posting.business_date,
            client_txn_id=data["client_txn_id"],
            created_by=actor.id,
        )
        db.session.add(adjustment)
        db.session.flush()
        if delta > 0:
            ledger.receive(
                posting,
                delta,
                origin=BatchOrigin.ADJUSTMENT,
                movement_type=MovementType.ADJUSTMENT_PLUS,
                source_type="ADJUSTMENT",
                source_id=adjustment.id,
                posting_key=f"ADJ:{adjustment.id}:IN",
                unit_cost=data.get("unit_cost"),
                arrived_at=utcnow(),
            )
            adjustment.cost_value = ledger.stock_value(
                delta, data.get("unit_cost"), product.stock_unit
            )
        else:
            takes = ledger.issue(
                posting,
                -delta,
                movement_type=MovementType.ADJUSTMENT_MINUS,
                source_type="ADJUSTMENT",
                source_id=adjustment.id,
                key_prefix=f"ADJ:{adjustment.id}:OUT",
            )
            adjustment.cost_value = ledger.takes_value(takes, product.stock_unit)
        audit(
            ctx,
            actor,
            "stock.adjusted",
            "stock_adjustment",
            adjustment,
            reason=data["reason_code"],
            after={"product": product.public_id, "qty_delta": delta},
        )
        return adjustment

    adjustment, created = _post(ctx, StockAdjustment, data, product, same, work)
    return adjustment_payload(adjustment, product, with_stock=True), created


def _doc_common(doc, product: Product, names: dict, users: dict) -> dict:
    return {
        "id": doc.public_id,
        "product": _brief(product, names),
        "stock_unit": product.stock_unit,
        "reason_code": doc.reason_code,
        "note": doc.note,
        "cost_value": money_out(doc.cost_value),
        "business_date": doc.business_date.isoformat(),
        "created_at": doc.created_at.isoformat() + "Z",
        "created_by": users.get(doc.created_by),
        "client_txn_id": doc.client_txn_id,
    }


def adjustment_payload(
    adjustment: StockAdjustment,
    product: Product,
    *,
    names: dict | None = None,
    users: dict | None = None,
    with_stock: bool = False,
) -> dict:
    names = names or _names([product])
    users = users if users is not None else users_brief([adjustment.created_by])
    qty = abs(adjustment.qty_delta)
    payload = {
        **_doc_common(adjustment, product, names, users),
        "direction": "IN" if adjustment.qty_delta > 0 else "OUT",
        "quantity": qty,
        "quantity_display": qty_out(qty, product.stock_unit),
        "unit_cost": cost_out(adjustment.unit_cost),
    }
    if with_stock:
        payload["stock"], payload["warnings"] = _stock_after(product)
    return payload


def _filtered(ctx, model, query, extra):
    stall = get_stall(ctx)
    stmt = select(model).where(model.tenant_id == ctx.tenant_id, model.stall_id == stall.id)
    if query.get("product"):
        _, product = get_product(ctx, query["product"])
        stmt = stmt.where(model.product_id == product.id)
    if query.get("reason_code"):
        stmt = stmt.where(model.reason_code == query["reason_code"])
    if query.get("date_from"):
        stmt = stmt.where(model.business_date >= query["date_from"])
    if query.get("date_to"):
        stmt = stmt.where(model.business_date <= query["date_to"])
    stmt = extra(stmt)
    rows = list(
        db.session.execute(
            stmt.order_by(model.id.desc()).limit(query["limit"] + 1).offset(query["offset"])
        ).scalars()
    )
    page = rows[: query["limit"]]
    products = _products_by_id(r.product_id for r in page)
    return (
        page,
        products,
        _names(products.values()),
        users_brief(r.created_by for r in page),
        (len(rows) > query["limit"]),
    )


def list_adjustments(ctx: TenantContext, query: dict) -> dict:
    def extra(stmt):
        if query.get("direction") == "IN":
            return stmt.where(StockAdjustment.qty_delta > 0)
        if query.get("direction") == "OUT":
            return stmt.where(StockAdjustment.qty_delta < 0)
        return stmt

    page, products, names, users, more = _filtered(ctx, StockAdjustment, query, extra)
    return {
        "adjustments": [
            adjustment_payload(a, products[a.product_id], names=names, users=users) for a in page
        ],
        "has_more": more,
    }


def get_adjustment(ctx: TenantContext, public_id: str) -> dict:
    stall = get_stall(ctx)
    found = db.session.execute(
        select(StockAdjustment).where(
            StockAdjustment.public_id == public_id,
            StockAdjustment.tenant_id == ctx.tenant_id,
            StockAdjustment.stall_id == stall.id,
        )
    ).scalar_one_or_none()
    if found is None:
        raise AdjustmentNotFound()
    return adjustment_payload(found, _products_by_id([found.product_id])[found.product_id])


# ---------------------------------------------------------------- wastage and damage


def record_loss(ctx: TenantContext, actor: User, data: dict) -> tuple[dict, bool]:
    _, product = get_product(ctx, data["product"])
    movement_type = MovementType.DAMAGE if data["loss_type"] == "DAMAGE" else MovementType.WASTAGE

    def same(found: WastageEntry) -> bool:
        return (found.product_id, found.quantity, found.loss_type, found.reason_code) == (
            product.id,
            data["quantity"],
            data["loss_type"],
            data["reason_code"],
        )

    def work() -> WastageEntry:
        posting = _posting(ctx, product, actor)
        entry = WastageEntry(
            tenant_id=ctx.tenant_id,
            stall_id=product.stall_id,
            product_id=product.id,
            loss_type=data["loss_type"],
            quantity=data["quantity"],
            reason_code=data["reason_code"],
            note=data.get("note"),
            source_type="MANUAL",
            business_date=posting.business_date,
            client_txn_id=data["client_txn_id"],
            created_by=actor.id,
        )
        db.session.add(entry)
        db.session.flush()
        takes = ledger.issue(
            posting,
            data["quantity"],
            movement_type=movement_type,
            source_type="WASTAGE",
            source_id=entry.id,
            key_prefix=f"WST:{entry.id}",
        )
        entry.cost_value = ledger.takes_value(takes, product.stock_unit)
        audit(
            ctx,
            actor,
            "stock.wastage_recorded" if movement_type == "WASTAGE" else "stock.damage_recorded",
            "wastage_entry",
            entry,
            reason=data["reason_code"],
            after={"product": product.public_id, "quantity": data["quantity"]},
        )
        return entry

    entry, created = _post(ctx, WastageEntry, data, product, same, work)
    return loss_payload(entry, product, with_stock=True), created


def loss_payload(
    entry: WastageEntry,
    product: Product,
    *,
    names: dict | None = None,
    users: dict | None = None,
    with_stock: bool = False,
) -> dict:
    names = names or _names([product])
    users = users if users is not None else users_brief([entry.created_by])
    payload = {
        **_doc_common(entry, product, names, users),
        "loss_type": entry.loss_type,
        "quantity": entry.quantity,
        "quantity_display": qty_out(entry.quantity, product.stock_unit),
    }
    if with_stock:
        payload["stock"], payload["warnings"] = _stock_after(product)
    return payload


def list_losses(ctx: TenantContext, query: dict) -> dict:
    def extra(stmt):
        if query.get("loss_type"):
            return stmt.where(WastageEntry.loss_type == query["loss_type"])
        return stmt

    page, products, names, users, more = _filtered(ctx, WastageEntry, query, extra)
    return {
        "entries": [
            loss_payload(e, products[e.product_id], names=names, users=users) for e in page
        ],
        "has_more": more,
    }


def get_loss(ctx: TenantContext, public_id: str) -> dict:
    stall = get_stall(ctx)
    found = db.session.execute(
        select(WastageEntry).where(
            WastageEntry.public_id == public_id,
            WastageEntry.tenant_id == ctx.tenant_id,
            WastageEntry.stall_id == stall.id,
        )
    ).scalar_one_or_none()
    if found is None:
        raise WastageNotFound()
    return loss_payload(found, _products_by_id([found.product_id])[found.product_id])
