"""Stock reservations for online orders (SRS CR-16 to CR-18, M08-F3).

* ``reserve`` holds stock for an order line when the order is placed. The check and the
  hold happen under the product's stock-row lock, so two customers racing for the last
  kilo can't both get it (AC-M08-4): the second sees the first's reservation.
* ``consume`` finalizes a line: the reservation is released and the actual gross weight
  leaves stock FIFO as SALE_ONLINE (AC-M08-3).
* ``release`` gives the stock back on reject, cancel, expiry or "unavailable".

These functions never commit; the orders module calls them inside its own transaction
(and ``reserve_lines`` for multi-line orders, which locks products in ascending id order).
All of them are idempotent: repeating a call for the same order line changes nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select

from app.core.time import utcnow
from app.extensions import db
from app.modules.inventory import ledger
from app.modules.inventory.models import (
    MovementType,
    ReservationCloseReason,
    ReservationStatus,
    StockLevel,
    StockReservation,
)

ORDER_ITEM = "ORDER_ITEM"


class ReservationError(ledger.StockPostingError):
    """The reservation is closed, or the call conflicts with how it was made."""


def online_available(level: StockLevel | None) -> int:
    """CR-17: on-hand - reserved - online buffer, never below 0; 0 when sold out online."""
    if level is None or level.is_sold_out_online:
        return 0
    return max(0, level.on_hand_qty - level.reserved_qty - level.online_buffer_qty)


@dataclass(frozen=True)
class Line:
    product_id: int
    source_id: int
    qty: int
    source_type: str = ORDER_ITEM


def _find(stall_id: int, source_type: str, source_id: int, *, lock: bool = False):
    stmt = select(StockReservation).where(
        StockReservation.stall_id == stall_id,
        StockReservation.source_type == source_type,
        StockReservation.source_id == source_id,
    )
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return db.session.execute(stmt).scalar_one_or_none()


def reserve(
    *,
    tenant_id: int,
    stall_id: int,
    product_id: int,
    source_id: int,
    qty: int,
    source_type: str = ORDER_ITEM,
    actor_id: int | None = None,
    expires_at: datetime | None = None,
) -> StockReservation:
    """Hold ``qty`` for one order line, or raise InsufficientStockError (nothing held)."""
    if qty <= 0:
        raise ledger.StockPostingError("quantity must be positive")
    level = ledger.lock_level(tenant_id, stall_id, product_id)
    existing = _find(stall_id, source_type, source_id)  # read after the lock: up to date
    if existing is not None:
        if existing.product_id != product_id or existing.qty != qty:
            raise ReservationError("this order line already holds a different reservation")
        return existing
    available = online_available(level)
    if qty > available:
        raise ledger.InsufficientStockError(available, qty)
    level.reserved_qty += qty
    level.version += 1
    reservation = StockReservation(
        tenant_id=tenant_id,
        stall_id=stall_id,
        product_id=product_id,
        source_type=source_type,
        source_id=source_id,
        qty=qty,
        status=ReservationStatus.ACTIVE,
        expires_at=expires_at,
        created_by=actor_id,
    )
    db.session.add(reservation)
    db.session.flush()
    return reservation


def reserve_lines(
    *,
    tenant_id: int,
    stall_id: int,
    lines: list[Line],
    actor_id: int | None = None,
    expires_at: datetime | None = None,
) -> list[StockReservation]:
    """Reserve every line of an order, or none (the caller rolls back on error).

    Lines are locked in ascending product id so two multi-line orders never deadlock."""
    ordered = sorted(lines, key=lambda line: (line.product_id, line.source_id))
    return [
        reserve(
            tenant_id=tenant_id,
            stall_id=stall_id,
            product_id=line.product_id,
            source_type=line.source_type,
            source_id=line.source_id,
            qty=line.qty,
            actor_id=actor_id,
            expires_at=expires_at,
        )
        for line in ordered
    ]


def _lock_for_change(stall_id: int, source_type: str, source_id: int):
    """Lock the stock row, then the reservation (global lock order)."""
    found = _find(stall_id, source_type, source_id)
    if found is None:
        return None, None
    level = ledger.lock_level(found.tenant_id, found.stall_id, found.product_id)
    return level, _find(stall_id, source_type, source_id, lock=True)


def _close(reservation: StockReservation, status: str, reason: str) -> None:
    reservation.status = status
    reservation.close_reason = reason
    reservation.closed_at = utcnow()


def release(
    *, stall_id: int, source_id: int, reason: str, source_type: str = ORDER_ITEM
) -> StockReservation | None:
    """Give the held quantity back. Releasing a closed reservation changes nothing."""
    if reason not in ReservationCloseReason.ALL or reason == ReservationCloseReason.FINALIZED:
        raise ReservationError(f"invalid release reason {reason!r}")
    level, reservation = _lock_for_change(stall_id, source_type, source_id)
    if reservation is None or reservation.status != ReservationStatus.ACTIVE:
        return reservation
    if level.reserved_qty < reservation.qty:
        raise ledger.StockPostingError("reserved stock would go negative")
    level.reserved_qty -= reservation.qty
    level.version += 1
    _close(reservation, ReservationStatus.RELEASED, reason)
    db.session.flush()
    return reservation


def consume(
    *,
    stall_id: int,
    source_id: int,
    actual_qty: int,
    actor_id: int,
    business_date: date,
    source_type: str = ORDER_ITEM,
) -> list[ledger.Take]:
    """Finalize a line: release the hold and issue the actual gross weight as SALE_ONLINE.

    The actual weight may differ from the reservation (AC-M08-3); on-hand still can't go
    below zero. Repeating the call for a finalized line returns [] and changes nothing."""
    level, reservation = _lock_for_change(stall_id, source_type, source_id)
    if reservation is None:
        raise ReservationError("no reservation for this order line")
    if reservation.status == ReservationStatus.CONSUMED:
        return []
    if reservation.status != ReservationStatus.ACTIVE:
        raise ReservationError("reservation already released")
    if level.reserved_qty < reservation.qty:
        raise ledger.StockPostingError("reserved stock would go negative")
    level.reserved_qty -= reservation.qty
    takes = ledger.issue(
        ledger.Posting(
            tenant_id=reservation.tenant_id,
            stall_id=reservation.stall_id,
            product_id=reservation.product_id,
            actor_id=actor_id,
            business_date=business_date,
        ),
        actual_qty,
        movement_type=MovementType.SALE_ONLINE,
        source_type=reservation.source_type,
        source_id=reservation.source_id,
        key_prefix=f"RES:{reservation.id}:SALE",
        level=level,
    )
    _close(reservation, ReservationStatus.CONSUMED, ReservationCloseReason.FINALIZED)
    reservation.consumed_qty = actual_qty
    db.session.flush()
    return takes


def expire_due(now: datetime | None = None, limit: int = 100) -> int:
    """Safety net (BR-M08-6): release ACTIVE reservations past ``expires_at``. Each is
    re-checked under its locks, so this can run beside live order traffic or another
    worker. Returns how many were released; the caller commits."""
    now = now or utcnow()
    due = db.session.execute(
        select(StockReservation.stall_id, StockReservation.source_type, StockReservation.source_id)
        .where(
            StockReservation.status == ReservationStatus.ACTIVE,
            StockReservation.expires_at < now,
        )
        .order_by(StockReservation.product_id, StockReservation.id)
        .limit(limit)
    ).all()
    released = 0
    for stall_id, source_type, source_id in due:
        _, reservation = _lock_for_change(stall_id, source_type, source_id)
        if (
            reservation is not None
            and reservation.status == ReservationStatus.ACTIVE
            and reservation.expires_at is not None
            and reservation.expires_at < now
        ):
            release(
                stall_id=stall_id,
                source_type=source_type,
                source_id=source_id,
                reason="EXPIRED",
            )
            released += 1
    return released
