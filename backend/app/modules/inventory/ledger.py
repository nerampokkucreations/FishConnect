"""Stock posting. These functions never commit: they run inside the caller's transaction, so
stock changes are saved if and only if the business document (e.g. a purchase) is.

Rules (BR-M08-1): on-hand is never edited directly. Every change is a batch change plus a
``stock_movements`` row, and ``stock_levels`` is updated under a row lock in the same
transaction. Posting keys are unique per stall, so a retried posting can't apply twice.

Invariants, also enforced by CHECK constraints in MySQL:
* on-hand, reserved and every batch remainder are >= 0 (stock never goes negative);
* on-hand = sum of open batch remainders = sum of all movements (§8.10 reconciliation).

Lock order (DATABASE_DESIGN §6.4): the product's ``stock_levels`` row FIRST, then its
batches or reservations. Multi-product postings go in ascending product id. The same
order everywhere means concurrent postings queue up instead of deadlocking.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.dialects.mysql import insert as mysql_insert

from app.extensions import db
from app.modules.catalog.models import StockUnit
from app.modules.inventory.models import (
    BatchOrigin,
    BatchStatus,
    InventoryBatch,
    MovementType,
    StockLevel,
    StockMovement,
)

CENT = Decimal("0.01")


class StockPostingError(Exception):
    """Raised when a posting would break a stock invariant. The caller rolls back."""


class InsufficientStockError(StockPostingError):
    def __init__(self, available: int, requested: int) -> None:
        super().__init__(f"requested {requested}, available {available}")
        self.available = available
        self.requested = requested


@dataclass(frozen=True)
class Posting:
    """Who posts what, where and for which business day."""

    tenant_id: int
    stall_id: int
    product_id: int
    actor_id: int
    business_date: date


@dataclass(frozen=True)
class Take:
    """Quantity issued from one batch."""

    batch: InventoryBatch
    qty: int
    unit_cost: Decimal | None
    movement: StockMovement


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


def _select_level_for_update(product_id: int) -> StockLevel | None:
    return db.session.execute(
        select(StockLevel)
        .where(StockLevel.product_id == product_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def lock_level(tenant_id: int, stall_id: int, product_id: int) -> StockLevel:
    """Lock (creating if needed) the product's stock row. Every stock decision starts here.

    A missing row is created with INSERT ... ON DUPLICATE KEY UPDATE, so two transactions
    stocking a new product at the same moment queue on the row instead of failing."""
    level = _select_level_for_update(product_id)
    if level is None:
        db.session.execute(
            mysql_insert(StockLevel)
            .values(product_id=product_id, tenant_id=tenant_id, stall_id=stall_id)
            .on_duplicate_key_update(product_id=product_id)
        )
        level = _select_level_for_update(product_id)
    if level.tenant_id != tenant_id or level.stall_id != stall_id:
        raise StockPostingError("stock level belongs to another stall")
    return level


def stock_value(qty: int, unit_cost: Decimal | None, stock_unit: str) -> Decimal | None:
    """Value of ``qty`` (grams or pieces) at a cost per kg or per piece."""
    if unit_cost is None:
        return None
    units = Decimal(qty) / 1000 if stock_unit == StockUnit.GRAMS else Decimal(qty)
    return (units * unit_cost).quantize(CENT, rounding=ROUND_HALF_UP)


def takes_value(takes: Iterable[Take], stock_unit: str) -> Decimal | None:
    """Total cost of issued stock, or None if any batch cost is unknown."""
    total = Decimal("0.00")
    for take in takes:
        value = stock_value(take.qty, take.unit_cost, stock_unit)
        if value is None:
            return None
        total += value
    return total


def _movement(
    posting: Posting,
    batch: InventoryBatch,
    movement_type: str,
    qty_delta: int,
    *,
    source_type: str,
    source_id: int,
    posting_key: str,
    reversal_of_id: int | None = None,
) -> StockMovement:
    movement = StockMovement(
        tenant_id=posting.tenant_id,
        stall_id=posting.stall_id,
        product_id=posting.product_id,
        batch_id=batch.id,
        movement_type=movement_type,
        qty_delta=qty_delta,
        unit_cost=batch.unit_cost,
        source_type=source_type,
        source_id=source_id,
        reversal_of_id=reversal_of_id,
        posting_key=posting_key,
        business_date=posting.business_date,
        created_by=posting.actor_id,
    )
    db.session.add(movement)
    return movement


def receive(
    posting: Posting,
    qty: int,
    *,
    origin: str,
    movement_type: str,
    source_type: str,
    source_id: int,
    posting_key: str,
    unit_cost: Decimal | None,
    arrived_at: datetime,
    purchase_item_id: int | None = None,
    level: StockLevel | None = None,
) -> InventoryBatch:
    """Add stock: a new batch (lot) plus a positive movement."""
    if qty <= 0:
        raise StockPostingError("quantity must be positive")
    level = level or lock_level(posting.tenant_id, posting.stall_id, posting.product_id)
    batch = InventoryBatch(
        tenant_id=posting.tenant_id,
        stall_id=posting.stall_id,
        product_id=posting.product_id,
        purchase_item_id=purchase_item_id,
        origin=origin,
        arrived_at=arrived_at,
        business_date=posting.business_date,
        received_qty=qty,
        remaining_qty=qty,
        unit_cost=unit_cost,
        status=BatchStatus.OPEN,
    )
    db.session.add(batch)
    db.session.flush()
    _movement(
        posting,
        batch,
        movement_type,
        qty,
        source_type=source_type,
        source_id=source_id,
        posting_key=posting_key,
    )
    level.on_hand_qty += qty
    level.version += 1
    db.session.flush()
    _refresh_oldest(level)
    return batch


def issue(
    posting: Posting,
    qty: int,
    *,
    movement_type: str,
    source_type: str,
    source_id: int,
    key_prefix: str,
    level: StockLevel | None = None,
) -> list[Take]:
    """Take stock out FIFO (oldest batch first): one negative movement per batch used.

    Refuses (InsufficientStockError) rather than letting on-hand go below zero."""
    if qty <= 0:
        raise StockPostingError("quantity must be positive")
    level = level or lock_level(posting.tenant_id, posting.stall_id, posting.product_id)
    if level.on_hand_qty < qty:
        raise InsufficientStockError(level.on_hand_qty, qty)
    batches = db.session.execute(
        select(InventoryBatch)
        .where(
            InventoryBatch.product_id == posting.product_id,
            InventoryBatch.stall_id == posting.stall_id,
            InventoryBatch.status == BatchStatus.OPEN,
            InventoryBatch.remaining_qty > 0,
        )
        .order_by(InventoryBatch.arrived_at, InventoryBatch.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalars()
    takes: list[Take] = []
    left = qty
    for batch in batches:
        if left == 0:
            break
        take = min(batch.remaining_qty, left)
        batch.remaining_qty -= take
        if batch.remaining_qty == 0:
            batch.status = BatchStatus.DEPLETED
        movement = _movement(
            posting,
            batch,
            movement_type,
            -take,
            source_type=source_type,
            source_id=source_id,
            posting_key=f"{key_prefix}:{batch.id}",
        )
        takes.append(Take(batch=batch, qty=take, unit_cost=batch.unit_cost, movement=movement))
        left -= take
    if left:
        raise StockPostingError("open batches don't cover on-hand stock")
    level.on_hand_qty -= qty
    level.version += 1
    db.session.flush()
    _refresh_oldest(level)
    return takes


def restore(
    posting: Posting,
    *,
    source_type: str,
    source_id: int,
    movement_type: str = MovementType.VOID_REVERSAL,
    qty: int | None = None,
) -> int:
    """Put issued stock back into the batches it came from (DATABASE_DESIGN §7.2): a void
    or an uncut return. Each original movement is reversed at most once (unique
    ``reversal_of_id``); ``qty`` restores only part of it. Returns the quantity restored."""
    if movement_type not in MovementType.REVERSALS:
        raise StockPostingError("not a reversal movement type")
    level = lock_level(posting.tenant_id, posting.stall_id, posting.product_id)
    reversed_ids = select(StockMovement.reversal_of_id).where(
        StockMovement.reversal_of_id.is_not(None),
        StockMovement.stall_id == posting.stall_id,
    )
    originals = db.session.execute(
        select(StockMovement)
        .where(
            StockMovement.stall_id == posting.stall_id,
            StockMovement.product_id == posting.product_id,
            StockMovement.source_type == source_type,
            StockMovement.source_id == source_id,
            StockMovement.qty_delta < 0,
            StockMovement.id.not_in(reversed_ids),
        )
        .order_by(StockMovement.id)
    ).scalars()
    wanted = qty
    restored = 0
    for original in originals:
        back = -original.qty_delta if wanted is None else min(-original.qty_delta, wanted)
        if back <= 0:
            break
        batch = db.session.execute(
            select(InventoryBatch)
            .where(InventoryBatch.id == original.batch_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()
        if batch.status == BatchStatus.VOID:
            raise StockPostingError("batch was voided")
        batch.remaining_qty += back  # CHECK keeps remaining <= received
        batch.status = BatchStatus.OPEN
        _movement(
            posting,
            batch,
            movement_type,
            back,
            source_type=source_type,
            source_id=source_id,
            posting_key=f"REV:{original.id}",
            reversal_of_id=original.id,
        )
        restored += back
        if wanted is not None:
            wanted -= back
    if restored:
        level.on_hand_qty += restored
        level.version += 1
        db.session.flush()
        _refresh_oldest(level)
    return restored


def _refresh_oldest(level: StockLevel) -> None:
    level.oldest_batch_arrived_at = db.session.execute(
        select(func.min(InventoryBatch.arrived_at)).where(
            InventoryBatch.product_id == level.product_id,
            InventoryBatch.status == BatchStatus.OPEN,
            InventoryBatch.remaining_qty > 0,
        )
    ).scalar_one()


def receive_purchase_item(receipt: Receipt) -> InventoryBatch:
    """Create the batch and ARRIVAL movement for one purchase line (BR-M06-1). A fresh
    arrival also clears the product's "sold out online" switch (BR-M08-4)."""
    level = lock_level(receipt.tenant_id, receipt.stall_id, receipt.product_id)
    level.is_sold_out_online = False
    return receive(
        Posting(
            tenant_id=receipt.tenant_id,
            stall_id=receipt.stall_id,
            product_id=receipt.product_id,
            actor_id=receipt.actor_id,
            business_date=receipt.business_date,
        ),
        receipt.quantity,
        origin=BatchOrigin.PURCHASE,
        movement_type=MovementType.ARRIVAL,
        source_type="PURCHASE_ITEM",
        source_id=receipt.purchase_item_id,
        posting_key=f"purchase_item:{receipt.purchase_item_id}:arrival",
        unit_cost=receipt.unit_cost,
        arrived_at=receipt.arrived_at,
        purchase_item_id=receipt.purchase_item_id,
        level=level,
    )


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
    found = db.session.execute(
        select(InventoryBatch.tenant_id, InventoryBatch.stall_id, InventoryBatch.product_id).where(
            InventoryBatch.purchase_item_id == purchase_item_id
        )
    ).one()
    level = lock_level(*found)  # stock row first, then the batch (lock order)
    batch = db.session.execute(
        select(InventoryBatch)
        .where(InventoryBatch.purchase_item_id == purchase_item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    if batch.status != BatchStatus.OPEN or batch.remaining_qty != batch.received_qty:
        raise StockPostingError("batch already consumed")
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
