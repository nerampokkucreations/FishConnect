"""Stock posting. These functions never commit: they run inside the caller's transaction, so
stock changes are saved if and only if the business document (e.g. a purchase) is.

Rules (BR-M08-1): on-hand is never edited directly. Every change is a batch change plus a
``stock_movements`` row, and ``stock_levels`` is updated under a row lock in the same
transaction. Posting keys are unique per stall, so a retried posting can't apply twice.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import func, select

from app.extensions import db
from app.modules.inventory.models import (
    BatchOrigin,
    BatchStatus,
    InventoryBatch,
    MovementType,
    StockLevel,
    StockMovement,
)


class StockPostingError(Exception):
    """Raised when a posting would break a stock invariant. The caller rolls back."""


@dataclass(frozen=True)
class Receipt:
    tenant_id: int
    stall_id: int
    product_id: int
    purchase_item_id: int
    quantity: int
    unit_cost: Decimal | None
    arrived_at: datetime
    business_date: date
    actor_id: int


def _lock_level(tenant_id: int, stall_id: int, product_id: int) -> StockLevel:
    level = db.session.execute(
        select(StockLevel).where(StockLevel.product_id == product_id).with_for_update()
    ).scalar_one_or_none()
    if level is None:
        level = StockLevel(
            product_id=product_id, tenant_id=tenant_id, stall_id=stall_id, on_hand_qty=0
        )
        db.session.add(level)
        db.session.flush()
    if level.tenant_id != tenant_id or level.stall_id != stall_id:
        raise StockPostingError("stock level belongs to another stall")
    return level


def _refresh_oldest(level: StockLevel) -> None:
    level.oldest_batch_arrived_at = db.session.execute(
        select(func.min(InventoryBatch.arrived_at)).where(
            InventoryBatch.product_id == level.product_id,
            InventoryBatch.status == BatchStatus.OPEN,
            InventoryBatch.remaining_qty > 0,
        )
    ).scalar_one()


def receive_purchase_item(receipt: Receipt) -> InventoryBatch:
    """Create the batch and ARRIVAL movement for one purchase line (BR-M06-1)."""
    level = _lock_level(receipt.tenant_id, receipt.stall_id, receipt.product_id)
    batch = InventoryBatch(
        tenant_id=receipt.tenant_id,
        stall_id=receipt.stall_id,
        product_id=receipt.product_id,
        purchase_item_id=receipt.purchase_item_id,
        origin=BatchOrigin.PURCHASE,
        arrived_at=receipt.arrived_at,
        business_date=receipt.business_date,
        received_qty=receipt.quantity,
        remaining_qty=receipt.quantity,
        unit_cost=receipt.unit_cost,
        status=BatchStatus.OPEN,
    )
    db.session.add(batch)
    db.session.flush()
    db.session.add(
        StockMovement(
            tenant_id=receipt.tenant_id,
            stall_id=receipt.stall_id,
            product_id=receipt.product_id,
            batch_id=batch.id,
            movement_type=MovementType.ARRIVAL,
            qty_delta=receipt.quantity,
            unit_cost=receipt.unit_cost,
            source_type="PURCHASE_ITEM",
            source_id=receipt.purchase_item_id,
            posting_key=f"purchase_item:{receipt.purchase_item_id}:arrival",
            business_date=receipt.business_date,
            created_by=receipt.actor_id,
        )
    )
    level.on_hand_qty += receipt.quantity
    level.version += 1
    db.session.flush()
    _refresh_oldest(level)
    return batch


def batches_untouched(purchase_item_ids: list[int]) -> bool:
    """True if every batch from these lines is open and fully unconsumed (BR-M07-3)."""
    if not purchase_item_ids:
        return True
    touched = db.session.execute(
        select(func.count(InventoryBatch.id)).where(
            InventoryBatch.purchase_item_id.in_(purchase_item_ids),
            (InventoryBatch.status != BatchStatus.OPEN)
            | (InventoryBatch.remaining_qty != InventoryBatch.received_qty),
        )
    ).scalar_one()
    return touched == 0


def void_purchase_item(
    *, purchase_item_id: int, actor_id: int, business_date: date
) -> InventoryBatch:
    """Reverse the stock of an unconsumed purchase line with a PURCHASE_VOID movement."""
    batch = db.session.execute(
        select(InventoryBatch)
        .where(InventoryBatch.purchase_item_id == purchase_item_id)
        .with_for_update()
    ).scalar_one()
    if batch.status != BatchStatus.OPEN or batch.remaining_qty != batch.received_qty:
        raise StockPostingError("batch already consumed")
    level = _lock_level(batch.tenant_id, batch.stall_id, batch.product_id)
    arrival = db.session.execute(
        select(StockMovement).where(
            StockMovement.batch_id == batch.id,
            StockMovement.movement_type == MovementType.ARRIVAL,
        )
    ).scalar_one()
    db.session.add(
        StockMovement(
            tenant_id=batch.tenant_id,
            stall_id=batch.stall_id,
            product_id=batch.product_id,
            batch_id=batch.id,
            movement_type=MovementType.PURCHASE_VOID,
            qty_delta=-batch.remaining_qty,
            unit_cost=batch.unit_cost,
            source_type="PURCHASE_ITEM",
            source_id=purchase_item_id,
            reversal_of_id=arrival.id,
            posting_key=f"purchase_item:{purchase_item_id}:void",
            business_date=business_date,
            created_by=actor_id,
        )
    )
    if level.on_hand_qty < batch.remaining_qty:
        raise StockPostingError("on-hand would go negative")
    level.on_hand_qty -= batch.remaining_qty
    level.version += 1
    batch.remaining_qty = 0
    batch.status = BatchStatus.VOID
    db.session.flush()
    _refresh_oldest(level)
    return batch
