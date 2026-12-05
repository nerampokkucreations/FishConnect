"""Stock views and stock settings for stall staff (SRS M08-F1/F2/F6/F7/F9/F11).

Everything here is read-only except ``update_settings`` (online buffer and the "sold out
online" switch). On-hand itself changes only through ledger postings. Every query is
filtered by the server-resolved tenant and stall.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date

from sqlalchemy import and_, case, func, select

from app.core.errors import ValidationFailed
from app.extensions import db
from app.modules.auth.models import User
from app.modules.catalog.models import Product
from app.modules.catalog.products import get_product
from app.modules.catalog.serializers import products_payload, qty_out
from app.modules.inventory import ledger
from app.modules.inventory.common import audit, cost_out, money_out, today_ist, users_brief
from app.modules.inventory.errors import BatchNotFound
from app.modules.inventory.models import (
    BatchStatus,
    InventoryBatch,
    MovementType,
    StockAdjustment,
    StockLevel,
    StockMovement,
    StockReservation,
    WastageEntry,
)
from app.modules.inventory.reservations import online_available
from app.modules.inventory.tx import atomic
from app.modules.purchasing.models import Purchase, PurchaseItem
from app.modules.stalls.models import Stall
from app.modules.stalls.serializers import iso
from app.modules.stalls.services import get_stall
from app.modules.tenancy.access import TenantContext

IN_STOCK, LOW_STOCK, OUT_OF_STOCK, OVER_RESERVED = (
    "IN_STOCK",
    "LOW_STOCK",
    "OUT_OF_STOCK",
    "OVER_RESERVED",
)
ALERTS = {
    OVER_RESERVED: ("critical", "Reserved for online orders is more than the stock on hand."),
    OUT_OF_STOCK: ("warning", "Out of stock."),
    LOW_STOCK: ("info", "Running low."),
}


# ---------------------------------------------------------------- stock levels


def low_stock_limit(product: Product) -> int:
    """BR-M08-5: low when online-available < max(min order qty x 3, threshold)."""
    return max(product.min_qty * 3, product.low_stock_threshold_qty or 0)


def stock_status(product: Product, level: StockLevel | None) -> str:
    on_hand = level.on_hand_qty if level else 0
    reserved = level.reserved_qty if level else 0
    buffer = level.online_buffer_qty if level else 0
    if on_hand <= 0:
        return OUT_OF_STOCK
    if on_hand < reserved:
        return OVER_RESERVED
    if on_hand - reserved - buffer < low_stock_limit(product):
        return LOW_STOCK
    return IN_STOCK


def _status_condition(status: str):
    on_hand = func.coalesce(StockLevel.on_hand_qty, 0)
    reserved = func.coalesce(StockLevel.reserved_qty, 0)
    buffer = func.coalesce(StockLevel.online_buffer_qty, 0)
    limit = func.greatest(Product.min_qty * 3, func.coalesce(Product.low_stock_threshold_qty, 0))
    low = (on_hand - reserved - buffer) < limit
    covered = and_(on_hand > 0, on_hand >= reserved)
    return {
        OUT_OF_STOCK: on_hand <= 0,
        OVER_RESERVED: and_(on_hand > 0, on_hand < reserved),
        LOW_STOCK: and_(covered, low),
        IN_STOCK: and_(covered, ~low),
    }[status]


def _brief(product: Product, names: dict) -> dict:
    return {
        "id": product.public_id,
        "display_name": names[product.public_id]["display_name"],
        "is_active": product.is_active,
    }


def _names(products) -> dict:
    return {p["id"]: p for p in products_payload(list(products))}


def level_numbers(product: Product, level: StockLevel | None) -> dict:
    unit = product.stock_unit
    on_hand = level.on_hand_qty if level else 0
    reserved = level.reserved_qty if level else 0
    buffer = level.online_buffer_qty if level else 0
    available = online_available(level)
    limit = low_stock_limit(product)
    return {
        "stock_unit": unit,
        "on_hand_qty": on_hand,
        "on_hand_display": qty_out(on_hand, unit),
        "reserved_qty": reserved,
        "reserved_display": qty_out(reserved, unit),
        "online_buffer_qty": buffer,
        "online_available_qty": available,
        "online_available_display": qty_out(available, unit),
        "is_sold_out_online": bool(level and level.is_sold_out_online),
        "low_stock_limit_qty": limit,
        "low_stock_limit_display": qty_out(limit, unit),
        "status": stock_status(product, level),
        "oldest_batch_arrived_at": iso(level.oldest_batch_arrived_at) if level else None,
    }


def _level_payload(product: Product, level: StockLevel | None, names: dict) -> dict:
    return {"product": _brief(product, names), **level_numbers(product, level)}


def stock_warnings(product: Product, level: StockLevel | None) -> list[dict]:
    status = stock_status(product, level)
    if status == IN_STOCK:
        return []
    return [{"code": status, "message": ALERTS[status][1]}]


def list_stock(ctx: TenantContext, query: dict) -> dict:
    """The stock board: one row per product of the stall."""
    stall = get_stall(ctx)
    stmt = (
        select(Product, StockLevel)
        .outerjoin(StockLevel, StockLevel.product_id == Product.id)
        .where(Product.tenant_id == ctx.tenant_id, Product.stall_id == stall.id)
    )
    if query.get("in_stock") is True:
        stmt = stmt.where(StockLevel.on_hand_qty > 0)
    elif query.get("in_stock") is False:
        stmt = stmt.where((StockLevel.on_hand_qty.is_(None)) | (StockLevel.on_hand_qty <= 0))
    if query.get("status"):
        stmt = stmt.where(_status_condition(query["status"]))
    stmt = stmt.order_by(Product.sort_order, Product.id)
    rows = db.session.execute(stmt.limit(query["limit"] + 1).offset(query["offset"])).all()
    page = rows[: query["limit"]]
    names = {p["id"]: p for p in products_payload([product for product, _ in page])}
    return {
        "stock": [_level_payload(product, level, names) for product, level in page],
        "has_more": len(rows) > query["limit"],
    }


def product_stock(ctx: TenantContext, product_public_id: str) -> dict:
    """Stock level, open batches (FIFO order) and the latest ledger entries of one product."""
    stall, product = get_product(ctx, product_public_id)
    level = db.session.get(StockLevel, product.id)
    names = _names([product])
    batches = list(
        db.session.execute(
            select(InventoryBatch)
            .where(
                InventoryBatch.product_id == product.id,
                InventoryBatch.stall_id == stall.id,
                InventoryBatch.status == BatchStatus.OPEN,
            )
            .order_by(InventoryBatch.arrived_at, InventoryBatch.id)
        ).scalars()
    )
    movements = list(
        db.session.execute(
            select(StockMovement)
            .where(StockMovement.product_id == product.id, StockMovement.stall_id == stall.id)
            .order_by(StockMovement.id.desc())
            .limit(50)
        ).scalars()
    )
    return {
        **_level_payload(product, level, names),
        "batches": _batches_payload(batches, {product.id: product}, names),
        "movements": _movements_payload(movements, {product.id: product}, names),
    }


def stock_alerts(ctx: TenantContext) -> dict:
    """SRS M08-F6/F9: active products that are over-reserved, out of stock or low."""
    stall = get_stall(ctx)
    rows = db.session.execute(
        select(Product, StockLevel)
        .outerjoin(StockLevel, StockLevel.product_id == Product.id)
        .where(
            Product.tenant_id == ctx.tenant_id,
            Product.stall_id == stall.id,
            Product.is_active.is_(True),
        )
        .order_by(Product.sort_order, Product.id)
    ).all()
    flagged = [(p, lv, stock_status(p, lv)) for p, lv in rows]
    flagged = [row for row in flagged if row[2] != IN_STOCK]
    order = list(ALERTS)
    flagged.sort(key=lambda row: order.index(row[2]))
    names = _names([p for p, _, _ in flagged])
    counts = dict.fromkeys(ALERTS, 0)
    alerts = []
    for product, level, status in flagged:
        counts[status] += 1
        severity, message = ALERTS[status]
        alerts.append(
            {
                "type": status,
                "severity": severity,
                "message": message,
                **_level_payload(product, level, names),
            }
        )
    return {"alerts": alerts, "counts": counts}


def update_settings(ctx: TenantContext, actor: User, product_public_id: str, data: dict) -> dict:
    """Online buffer (M08-F8) and the "sold out online" switch (M08-F4, BR-M08-4)."""
    stall, product = get_product(ctx, product_public_id)

    def work() -> StockLevel:
        level = ledger.lock_level(ctx.tenant_id, stall.id, product.id)
        before = {
            "online_buffer_qty": level.online_buffer_qty,
            "is_sold_out_online": level.is_sold_out_online,
        }
        for field, value in data.items():
            setattr(level, field, value)
        level.version += 1
        audit(
            ctx,
            actor,
            "stock.settings_updated",
            "product",
            product,
            before=before,
            after={k: data[k] for k in sorted(data)},
        )
        return level

    level = atomic(work)
    return _level_payload(product, level, _names([product]))


# ---------------------------------------------------------------- movements (ledger)


def _source_refs(movements) -> dict[tuple[str, int], str]:
    """Public ids of the documents behind movements (purchase, adjustment, wastage)."""
    wanted: dict[str, set[int]] = defaultdict(set)
    for m in movements:
        wanted[m.source_type].add(m.source_id)
    refs: dict[tuple[str, int], str] = {}
    if wanted.get("PURCHASE_ITEM"):
        for item_id, public_id in db.session.execute(
            select(PurchaseItem.id, Purchase.public_id)
            .join(Purchase, Purchase.id == PurchaseItem.purchase_id)
            .where(PurchaseItem.id.in_(wanted["PURCHASE_ITEM"]))
        ):
            refs[("PURCHASE_ITEM", item_id)] = public_id
    for source_type, model in (("ADJUSTMENT", StockAdjustment), ("WASTAGE", WastageEntry)):
        if wanted.get(source_type):
            for doc_id, public_id in db.session.execute(
                select(model.id, model.public_id).where(model.id.in_(wanted[source_type]))
            ):
                refs[(source_type, doc_id)] = public_id
    return refs


SOURCE_NAMES = {"PURCHASE_ITEM": "PURCHASE", "ADJUSTMENT": "ADJUSTMENT", "WASTAGE": "WASTAGE"}


def _movements_payload(movements: list, products: dict[int, Product], names: dict) -> list:
    if not movements:
        return []
    batch_ids = {m.batch_id for m in movements}
    batches = dict(
        db.session.execute(
            select(InventoryBatch.id, InventoryBatch.public_id).where(
                InventoryBatch.id.in_(batch_ids)
            )
        ).all()
    )
    refs = _source_refs(movements)
    users = users_brief(m.created_by for m in movements)
    out = []
    for m in movements:
        product = products[m.product_id]
        out.append(
            {
                "type": m.movement_type,
                "product": _brief(product, names),
                "qty_delta": m.qty_delta,
                "qty_display": qty_out(m.qty_delta, product.stock_unit),
                "unit_cost": cost_out(m.unit_cost),
                "batch": batches.get(m.batch_id),
                "source_type": m.source_type,  # kept for existing clients
                "source": {
                    "type": SOURCE_NAMES.get(m.source_type, m.source_type),
                    "id": refs.get((m.source_type, m.source_id)),
                },
                "is_reversal": m.reversal_of_id is not None,
                "business_date": m.business_date.isoformat(),
                "created_at": iso(m.created_at),
                "created_by": users.get(m.created_by),
            }
        )
    return out


def _get_batch(ctx: TenantContext, stall: Stall, public_id: str) -> InventoryBatch:
    batch = db.session.execute(
        select(InventoryBatch).where(
            InventoryBatch.public_id == public_id,
            InventoryBatch.tenant_id == ctx.tenant_id,
            InventoryBatch.stall_id == stall.id,
        )
    ).scalar_one_or_none()
    if batch is None:
        raise BatchNotFound()
    return batch


def _products_by_id(ids) -> dict[int, Product]:
    ids = set(ids)
    if not ids:
        return {}
    return {
        p.id: p for p in db.session.execute(select(Product).where(Product.id.in_(ids))).scalars()
    }


def list_movements(ctx: TenantContext, query: dict) -> dict:
    """SRS M08-F2: the stock ledger, newest first, with filters."""
    stall = get_stall(ctx)
    stmt = select(StockMovement).where(
        StockMovement.tenant_id == ctx.tenant_id, StockMovement.stall_id == stall.id
    )
    if query.get("product"):
        _, product = get_product(ctx, query["product"])
        stmt = stmt.where(StockMovement.product_id == product.id)
    if query.get("batch"):
        stmt = stmt.where(StockMovement.batch_id == _get_batch(ctx, stall, query["batch"]).id)
    if query.get("movement_type"):
        stmt = stmt.where(StockMovement.movement_type == query["movement_type"])
    if query.get("date_from"):
        stmt = stmt.where(StockMovement.business_date >= query["date_from"])
    if query.get("date_to"):
        stmt = stmt.where(StockMovement.business_date <= query["date_to"])
    rows = list(
        db.session.execute(
            stmt.order_by(StockMovement.id.desc()).limit(query["limit"] + 1).offset(query["offset"])
        ).scalars()
    )
    page = rows[: query["limit"]]
    products = _products_by_id(m.product_id for m in page)
    return {
        "movements": _movements_payload(page, products, _names(products.values())),
        "has_more": len(rows) > query["limit"],
    }


# ---------------------------------------------------------------- batches (lots)


def _batches_payload(batches: list, products: dict[int, Product], names: dict) -> list:
    purchases = {}
    item_ids = {b.purchase_item_id for b in batches if b.purchase_item_id}
    if item_ids:
        purchases = dict(
            db.session.execute(
                select(PurchaseItem.id, Purchase.public_id)
                .join(Purchase, Purchase.id == PurchaseItem.purchase_id)
                .where(PurchaseItem.id.in_(item_ids))
            ).all()
        )
    today = today_ist()
    out = []
    for b in batches:
        product = products[b.product_id]
        unit = product.stock_unit
        used = 0 if b.status == BatchStatus.VOID else b.received_qty - b.remaining_qty
        out.append(
            {
                "id": b.public_id,
                "product": _brief(product, names),
                "origin": b.origin,
                "status": b.status,
                "purchase": purchases.get(b.purchase_item_id),
                "arrived_at": iso(b.arrived_at),
                "business_date": b.business_date.isoformat(),
                "age_days": (today - b.business_date).days,
                "received_qty": b.received_qty,
                "received_display": qty_out(b.received_qty, unit),
                "remaining_qty": b.remaining_qty,
                "remaining_display": qty_out(b.remaining_qty, unit),
                "used_qty": used,
                "unit_cost": cost_out(b.unit_cost),
                "remaining_value": money_out(
                    ledger.stock_value(b.remaining_qty, b.unit_cost, unit)
                ),
            }
        )
    return out


def list_batches(ctx: TenantContext, query: dict) -> dict:
    """SRS M08-F11: lots in FIFO order (oldest first)."""
    stall = get_stall(ctx)
    stmt = select(InventoryBatch).where(
        InventoryBatch.tenant_id == ctx.tenant_id, InventoryBatch.stall_id == stall.id
    )
    if query.get("product"):
        _, product = get_product(ctx, query["product"])
        stmt = stmt.where(InventoryBatch.product_id == product.id)
    if query["status"] != "all":
        stmt = stmt.where(InventoryBatch.status == query["status"].upper())
    rows = list(
        db.session.execute(
            stmt.order_by(InventoryBatch.arrived_at, InventoryBatch.id)
            .limit(query["limit"] + 1)
            .offset(query["offset"])
        ).scalars()
    )
    page = rows[: query["limit"]]
    products = _products_by_id(b.product_id for b in page)
    return {
        "batches": _batches_payload(page, products, _names(products.values())),
        "has_more": len(rows) > query["limit"],
    }


def batch_detail(ctx: TenantContext, public_id: str) -> dict:
    stall = get_stall(ctx)
    batch = _get_batch(ctx, stall, public_id)
    products = _products_by_id([batch.product_id])
    names = _names(products.values())
    movements = list(
        db.session.execute(
            select(StockMovement)
            .where(StockMovement.batch_id == batch.id, StockMovement.stall_id == stall.id)
            .order_by(StockMovement.id)
        ).scalars()
    )
    return {
        **_batches_payload([batch], products, names)[0],
        "movements": _movements_payload(movements, products, names),
    }


# ---------------------------------------------------------------- daily summary


SUMMARY_COLUMNS = {
    # column: (movement types, sign shown to the user)
    "purchased": ((MovementType.ARRIVAL, MovementType.UNRECORDED_ARRIVAL), 1),
    "purchase_voided": ((MovementType.PURCHASE_VOID,), -1),
    "sold_walkin": ((MovementType.SALE_WALKIN,), -1),
    "sold_online": ((MovementType.SALE_ONLINE,), -1),
    "returned": (MovementType.REVERSALS, 1),
    "wastage": ((MovementType.WASTAGE,), -1),
    "damaged": ((MovementType.DAMAGE,), -1),
    "adjusted_in": ((MovementType.ADJUSTMENT_PLUS,), 1),
    "adjusted_out": ((MovementType.ADJUSTMENT_MINUS,), -1),
    "transferred": (("TRANSFER_IN", "TRANSFER_OUT"), 1),
}
QTY_KEYS = ("opening", *SUMMARY_COLUMNS, "closing")


def daily_summary(ctx: TenantContext, query: dict) -> dict:
    """SRS M08-F7 / DATABASE_DESIGN §8.12: opening -> movements of the day -> closing,
    per product, straight from the ledger. Outflows are shown as positive numbers;
    closing = opening + purchased - purchase_voided - sold - wastage - damaged + returned
    + adjusted_in - adjusted_out + transferred."""
    today = today_ist()
    day: date = query.get("date") or today
    if day > today:
        raise ValidationFailed(details={"fields": {"date": ["Can't be in the future."]}})
    stall = get_stall(ctx)
    m = StockMovement

    def on_day(types):
        return func.sum(
            case((and_(m.business_date == day, m.movement_type.in_(types)), m.qty_delta), else_=0)
        )

    stmt = (
        select(
            m.product_id,
            func.sum(case((m.business_date < day, m.qty_delta), else_=0)).label("opening"),
            *(on_day(types).label(name) for name, (types, _) in SUMMARY_COLUMNS.items()),
            func.sum(m.qty_delta).label("closing"),
        )
        .where(m.tenant_id == ctx.tenant_id, m.stall_id == stall.id, m.business_date <= day)
        .group_by(m.product_id)
    )
    if query.get("product"):
        _, only = get_product(ctx, query["product"])
        stmt = stmt.where(m.product_id == only.id)
    rows = []
    for row in db.session.execute(stmt).mappings():
        quantities = {"opening": int(row["opening"]), "closing": int(row["closing"])}
        for name, (_, sign) in SUMMARY_COLUMNS.items():
            quantities[name] = sign * int(row[name])
        if any(quantities.values()):
            rows.append((row["product_id"], quantities))

    losses = defaultdict(lambda: None)
    for product_id, value in db.session.execute(
        select(WastageEntry.product_id, func.sum(WastageEntry.cost_value))
        .where(
            WastageEntry.tenant_id == ctx.tenant_id,
            WastageEntry.stall_id == stall.id,
            WastageEntry.business_date == day,
        )
        .group_by(WastageEntry.product_id)
    ):
        losses[product_id] = value

    products = _products_by_id(pid for pid, _ in rows)
    names = _names(products.values())
    levels = {}
    if day == today and products:
        levels = {
            lv.product_id: lv
            for lv in db.session.execute(
                select(StockLevel).where(StockLevel.product_id.in_(list(products)))
            ).scalars()
        }
    rows.sort(key=lambda r: (products[r[0]].sort_order, r[0]))
    totals: dict[str, dict[str, int]] = {}
    out = []
    for product_id, quantities in rows:
        product = products[product_id]
        unit = product.stock_unit
        bucket = totals.setdefault(unit, dict.fromkeys(QTY_KEYS, 0))
        for key in QTY_KEYS:
            bucket[key] += quantities[key]
        level = levels.get(product_id)
        out.append(
            {
                "product": _brief(product, names),
                "stock_unit": unit,
                "quantities": quantities,
                "display": {k: qty_out(v, unit) for k, v in quantities.items()},
                "loss_value": money_out(losses[product_id]),
                "reserved_qty": level.reserved_qty if level else (0 if day == today else None),
            }
        )
    return {
        "date": day.isoformat(),
        "is_today": day == today,
        "products": out,
        "totals": {
            unit: {"quantities": q, "display": {k: qty_out(v, unit) for k, v in q.items()}}
            for unit, q in totals.items()
        },
    }


# ---------------------------------------------------------------- reservations (read)


def list_reservations(ctx: TenantContext, query: dict) -> dict:
    stall = get_stall(ctx)
    r = StockReservation
    stmt = select(r).where(r.tenant_id == ctx.tenant_id, r.stall_id == stall.id)
    if query.get("product"):
        _, product = get_product(ctx, query["product"])
        stmt = stmt.where(r.product_id == product.id)
    if query["status"] != "ALL":
        stmt = stmt.where(r.status == query["status"])
    rows = list(
        db.session.execute(
            stmt.order_by(r.id.desc()).limit(query["limit"] + 1).offset(query["offset"])
        ).scalars()
    )
    page = rows[: query["limit"]]
    products = _products_by_id(x.product_id for x in page)
    names = _names(products.values())
    return {
        "reservations": [
            {
                "id": x.public_id,
                "product": _brief(products[x.product_id], names),
                "source_type": x.source_type,
                "qty": x.qty,
                "qty_display": qty_out(x.qty, products[x.product_id].stock_unit),
                "status": x.status,
                "close_reason": x.close_reason,
                "consumed_qty": x.consumed_qty,
                "expires_at": iso(x.expires_at),
                "created_at": iso(x.created_at),
                "closed_at": iso(x.closed_at),
            }
            for x in page
        ],
        "has_more": len(rows) > query["limit"],
    }
