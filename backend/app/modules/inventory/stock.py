"""Read-only stock views for stall staff (SRS M08-F1/F2/F11)."""

from __future__ import annotations

from sqlalchemy import select

from app.extensions import db
from app.modules.catalog.models import Product
from app.modules.catalog.products import get_product
from app.modules.catalog.serializers import products_payload, qty_out
from app.modules.inventory.models import BatchStatus, InventoryBatch, StockLevel, StockMovement
from app.modules.stalls.serializers import iso
from app.modules.stalls.services import get_stall
from app.modules.tenancy.access import TenantContext


def _level_payload(product: Product, level: StockLevel | None, names: dict) -> dict:
    on_hand = level.on_hand_qty if level else 0
    return {
        "product": {
            "id": product.public_id,
            "display_name": names[product.public_id]["display_name"],
            "is_active": product.is_active,
        },
        "stock_unit": product.stock_unit,
        "on_hand_qty": on_hand,
        "on_hand_display": qty_out(on_hand, product.stock_unit),
        "reserved_qty": level.reserved_qty if level else 0,
        "oldest_batch_arrived_at": iso(level.oldest_batch_arrived_at) if level else None,
    }


def list_stock(ctx: TenantContext, query: dict) -> dict:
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
    names = {p["id"]: p for p in products_payload([product])}
    unit = product.stock_unit
    batches = db.session.execute(
        select(InventoryBatch)
        .where(
            InventoryBatch.product_id == product.id,
            InventoryBatch.stall_id == stall.id,
            InventoryBatch.status == BatchStatus.OPEN,
        )
        .order_by(InventoryBatch.arrived_at, InventoryBatch.id)
    ).scalars()
    movements = db.session.execute(
        select(StockMovement)
        .where(StockMovement.product_id == product.id, StockMovement.stall_id == stall.id)
        .order_by(StockMovement.id.desc())
        .limit(50)
    ).scalars()
    return {
        **_level_payload(product, level, names),
        "batches": [
            {
                "id": b.public_id,
                "origin": b.origin,
                "arrived_at": iso(b.arrived_at),
                "business_date": b.business_date.isoformat(),
                "received_qty": b.received_qty,
                "remaining_qty": b.remaining_qty,
                "remaining_display": qty_out(b.remaining_qty, unit),
                "unit_cost": None if b.unit_cost is None else f"{b.unit_cost:.4f}",
            }
            for b in batches
        ],
        "movements": [
            {
                "type": m.movement_type,
                "qty_delta": m.qty_delta,
                "unit_cost": None if m.unit_cost is None else f"{m.unit_cost:.4f}",
                "source_type": m.source_type,
                "business_date": m.business_date.isoformat(),
                "created_at": iso(m.created_at),
            }
            for m in movements
        ],
    }
