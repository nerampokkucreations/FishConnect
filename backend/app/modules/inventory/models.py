"""Inventory models (docs/DATABASE_DESIGN.md §5.5).

* ``inventory_batches``: one lot per received purchase line (FIFO, lot cost).
* ``stock_levels``: one summary row per product - the row locked for stock decisions.
* ``stock_movements``: append-only ledger. MySQL triggers reject UPDATE and DELETE.
* ``stock_reservations``: quantity held for online order lines (SRS CR-16).
* ``stock_adjustments`` / ``wastage_entries``: the business documents behind manual
  adjustments and wastage or damage; their stock effect is in ``stock_movements``.

Quantities are integers in the product's stock unit (grams or pieces). Every table carries
``tenant_id``/``stall_id`` and references ``stalls(tenant_id, id)`` and
``products(stall_id, id)`` with composite foreign keys.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.models_common import (
    BigId,
    DateTime6,
    IntId,
    ascii_char,
    created_at_column,
    pk_column,
    public_id_column,
    updated_at_column,
)

UnitCost = sa.Numeric(12, 4)  # per kg (gram products) or per piece


class BatchOrigin:
    PURCHASE = "PURCHASE"
    ADJUSTMENT = "ADJUSTMENT"
    UNRECORDED = "UNRECORDED"
    RETURN = "RETURN"


class BatchStatus:
    OPEN = "OPEN"
    DEPLETED = "DEPLETED"
    VOID = "VOID"


class MovementType:
    ARRIVAL = "ARRIVAL"
    SALE_WALKIN = "SALE_WALKIN"
    SALE_ONLINE = "SALE_ONLINE"
    WASTAGE = "WASTAGE"
    DAMAGE = "DAMAGE"
    ADJUSTMENT_PLUS = "ADJUSTMENT_PLUS"
    ADJUSTMENT_MINUS = "ADJUSTMENT_MINUS"
    UNRECORDED_ARRIVAL = "UNRECORDED_ARRIVAL"
    RETURN_TO_STOCK = "RETURN_TO_STOCK"
    VOID_REVERSAL = "VOID_REVERSAL"
    PURCHASE_VOID = "PURCHASE_VOID"

    ALL = (
        "ARRIVAL",
        "SALE_WALKIN",
        "SALE_ONLINE",
        "WASTAGE",
        "DAMAGE",
        "ADJUSTMENT_PLUS",
        "ADJUSTMENT_MINUS",
        "UNRECORDED_ARRIVAL",
        "RETURN_TO_STOCK",
        "VOID_REVERSAL",
        "PURCHASE_VOID",
        "TRANSFER_IN",
        "TRANSFER_OUT",
    )
    SALES = (SALE_WALKIN, SALE_ONLINE)
    REVERSALS = (VOID_REVERSAL, RETURN_TO_STOCK)


class ReservationStatus:
    ACTIVE = "ACTIVE"
    CONSUMED = "CONSUMED"
    RELEASED = "RELEASED"


class ReservationCloseReason:
    FINALIZED = "FINALIZED"
    ALL = ("FINALIZED", "CANCELLED", "REJECTED", "EXPIRED", "UNAVAILABLE")


class AdjustmentReason:
    IN = ("FOUND_STOCK", "COUNT_CORRECTION", "DATA_ENTRY_ERROR", "CUSTOMER_RETURN", "OTHER")
    OUT = ("COUNT_CORRECTION", "DATA_ENTRY_ERROR", "OTHER")
    ALL = (*IN, "UNRECORDED_ARRIVAL", "DAY_CLOSE_VARIANCE")


class LossType:
    WASTAGE = "WASTAGE"
    DAMAGE = "DAMAGE"
    ALL = (WASTAGE, DAMAGE)


class LossReason:
    WASTAGE = (
        "SPOILED",
        "UNSOLD_DISCARDED",
        "RETURNED_UNFIT",
        "CUSTOMER_RETURN_UNFIT",
        "CUT_NOT_COLLECTED",
        "THEFT_MISSING",
        "OTHER",
    )
    DAMAGE = ("DAMAGED_IN_TRANSIT", "DAMAGED_IN_STORAGE", "DAMAGED_HANDLING", "OTHER")
    ALL = (*WASTAGE, *DAMAGE[:-1], "DAY_CLOSE_VARIANCE")


def _in(values) -> str:
    return "(" + ",".join(f"'{v}'" for v in values) + ")"


class InventoryBatch(db.Model):
    __tablename__ = "inventory_batches"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "id"),
        sa.UniqueConstraint("purchase_item_id"),
        sa.Index("ix_inventory_batches_fifo", "product_id", "status", "arrived_at", "id"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(["stall_id", "product_id"], ["products.stall_id", "products.id"]),
        sa.ForeignKeyConstraint(
            ["stall_id", "purchase_item_id"], ["purchase_items.stall_id", "purchase_items.id"]
        ),
        sa.CheckConstraint(
            "received_qty > 0 AND remaining_qty >= 0 AND remaining_qty <= received_qty",
            name="qty",
        ),
        sa.CheckConstraint("status IN ('OPEN','DEPLETED','VOID')", name="status"),
        sa.CheckConstraint(
            "origin IN ('PURCHASE','ADJUSTMENT','UNRECORDED','RETURN')", name="origin"
        ),
        sa.CheckConstraint("unit_cost IS NULL OR unit_cost >= 0", name="cost"),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    product_id = sa.Column(BigId, nullable=False)
    purchase_item_id = sa.Column(BigId)  # NULL for adjustment / unrecorded batches
    origin: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    arrived_at = sa.Column(DateTime6, nullable=False)
    business_date = sa.Column(sa.Date, nullable=False)
    received_qty = sa.Column(IntId, nullable=False)
    remaining_qty = sa.Column(sa.Integer, nullable=False)
    unit_cost = sa.Column(UnitCost)  # landed cost; NULL = unknown
    status: Mapped[str] = mapped_column(
        sa.String(10), nullable=False, default=BatchStatus.OPEN, server_default="OPEN"
    )
    created_at = created_at_column()
    updated_at = updated_at_column()


class StockLevel(db.Model):
    __tablename__ = "stock_levels"
    __table_args__ = (
        sa.Index("ix_stock_levels_stall_id", "stall_id"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(["stall_id", "product_id"], ["products.stall_id", "products.id"]),
        sa.CheckConstraint(
            "on_hand_qty >= 0 AND reserved_qty >= 0 AND online_buffer_qty >= 0", name="nonneg"
        ),
    )

    product_id = sa.Column(BigId, primary_key=True, autoincrement=False)
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    on_hand_qty = sa.Column(sa.Integer, nullable=False, default=0, server_default="0")
    reserved_qty = sa.Column(sa.Integer, nullable=False, default=0, server_default="0")
    online_buffer_qty = sa.Column(sa.Integer, nullable=False, default=0, server_default="0")
    is_sold_out_online: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.text("0")
    )
    oldest_batch_arrived_at = sa.Column(DateTime6)
    version = sa.Column(IntId, nullable=False, default=0, server_default="0")
    updated_at = updated_at_column()


class StockMovement(db.Model):
    """Immutable: corrections are new rows (``reversal_of_id``), never updates."""

    __tablename__ = "stock_movements"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "posting_key"),  # idempotent posting
        sa.UniqueConstraint("reversal_of_id"),  # a movement can be reversed once
        sa.Index("ix_stock_movements_product_id_business_date", "product_id", "business_date"),
        sa.Index(
            "ix_stock_movements_stall_date_type", "stall_id", "business_date", "movement_type"
        ),
        sa.Index("ix_stock_movements_source", "source_type", "source_id"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(["stall_id", "product_id"], ["products.stall_id", "products.id"]),
        sa.ForeignKeyConstraint(
            ["stall_id", "batch_id"], ["inventory_batches.stall_id", "inventory_batches.id"]
        ),
        sa.ForeignKeyConstraint(["reversal_of_id"], ["stock_movements.id"]),
        sa.CheckConstraint("qty_delta <> 0", name="delta"),
        sa.CheckConstraint(f"movement_type IN {_in(MovementType.ALL)}", name="type"),
    )

    id = pk_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    product_id = sa.Column(BigId, nullable=False)
    batch_id = sa.Column(BigId, nullable=False)
    movement_type: Mapped[str] = mapped_column(sa.String(20), nullable=False)
    qty_delta = sa.Column(sa.Integer, nullable=False)  # + into stock, - out of stock
    unit_cost = sa.Column(UnitCost)  # batch cost snapshot (COGS)
    source_type: Mapped[str] = mapped_column(sa.String(20), nullable=False)
    source_id = sa.Column(BigId, nullable=False)
    reversal_of_id = sa.Column(BigId)
    posting_key = sa.Column(
        mysql.VARCHAR(120, charset="ascii", collation="ascii_bin"), nullable=False
    )
    business_date = sa.Column(sa.Date, nullable=False)
    created_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    created_at = created_at_column()


class StockReservation(db.Model):
    """Stock held for one online order line (SRS CR-16). ``source_type``/``source_id``
    name the line; the orders module adds its foreign key when it exists."""

    __tablename__ = "stock_reservations"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "source_type", "source_id"),  # one per order line
        sa.Index("ix_stock_reservations_product_id_status", "product_id", "status"),
        sa.Index("ix_stock_reservations_status_expires_at", "status", "expires_at"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(["stall_id", "product_id"], ["products.stall_id", "products.id"]),
        sa.CheckConstraint("qty > 0", name="qty"),
        sa.CheckConstraint("status IN ('ACTIVE','CONSUMED','RELEASED')", name="status"),
        sa.CheckConstraint(
            "(status = 'ACTIVE' AND closed_at IS NULL AND close_reason IS NULL) OR "
            "(status <> 'ACTIVE' AND closed_at IS NOT NULL AND close_reason IS NOT NULL)",
            name="closed",
        ),
        sa.CheckConstraint(
            f"close_reason IS NULL OR close_reason IN {_in(ReservationCloseReason.ALL)}",
            name="reason",
        ),
        sa.CheckConstraint(
            "consumed_qty IS NULL OR (status = 'CONSUMED' AND consumed_qty > 0)",
            name="consumed",
        ),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    product_id = sa.Column(BigId, nullable=False)
    source_type: Mapped[str] = mapped_column(sa.String(20), nullable=False)
    source_id = sa.Column(BigId, nullable=False)
    qty = sa.Column(IntId, nullable=False)  # estimated gross grams or pieces
    status: Mapped[str] = mapped_column(
        sa.String(10), nullable=False, default=ReservationStatus.ACTIVE, server_default="ACTIVE"
    )
    expires_at = sa.Column(DateTime6)  # safety net for orphan clean-up (BR-M08-6)
    consumed_qty = sa.Column(IntId)  # actual gross at finalization
    closed_at = sa.Column(DateTime6)
    close_reason = sa.Column(sa.String(20))
    created_by = sa.Column(BigId, sa.ForeignKey("users.id"))
    created_at = created_at_column()
    updated_at = updated_at_column()


class StockAdjustment(db.Model):
    """A manual stock correction with a reason (SRS M08-F5)."""

    __tablename__ = "stock_adjustments"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "client_txn_id", name="uk_stock_adjustments_txn"),
        sa.Index("ix_stock_adjustments_stall_id_business_date", "stall_id", "business_date"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(["stall_id", "product_id"], ["products.stall_id", "products.id"]),
        sa.CheckConstraint("qty_delta <> 0", name="delta"),
        sa.CheckConstraint(f"reason_code IN {_in(AdjustmentReason.ALL)}", name="reason"),
        sa.CheckConstraint("unit_cost IS NULL OR (unit_cost >= 0 AND qty_delta > 0)", name="cost"),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    product_id = sa.Column(BigId, nullable=False)
    qty_delta = sa.Column(sa.Integer, nullable=False)
    reason_code: Mapped[str] = mapped_column(sa.String(30), nullable=False)
    note = sa.Column(sa.String(300))
    unit_cost = sa.Column(UnitCost)  # cost of stock added (IN only); NULL = unknown
    cost_value = sa.Column(sa.Numeric(12, 2))  # value moved; NULL if any cost is unknown
    business_date = sa.Column(sa.Date, nullable=False)
    client_txn_id = sa.Column(ascii_char(36), nullable=False)  # idempotency key
    created_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    created_at = created_at_column()


class WastageEntry(db.Model):
    """Fish lost as wastage (spoiled, unsold, ...) or damage (SRS M17, CR-15)."""

    __tablename__ = "wastage_entries"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "client_txn_id", name="uk_wastage_entries_txn"),
        sa.Index("ix_wastage_entries_stall_id_business_date", "stall_id", "business_date"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(["stall_id", "product_id"], ["products.stall_id", "products.id"]),
        sa.CheckConstraint("quantity > 0", name="qty"),
        sa.CheckConstraint(f"loss_type IN {_in(LossType.ALL)}", name="type"),
        sa.CheckConstraint(f"reason_code IN {_in(LossReason.ALL)}", name="reason"),
        sa.CheckConstraint("cost_value IS NULL OR cost_value >= 0", name="cost"),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    product_id = sa.Column(BigId, nullable=False)
    loss_type: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    quantity = sa.Column(IntId, nullable=False)
    reason_code: Mapped[str] = mapped_column(sa.String(30), nullable=False)
    cost_value = sa.Column(sa.Numeric(12, 2))  # sum of qty x batch cost; NULL if unknown
    source_type = sa.Column(sa.String(20))  # MANUAL now; ORDER / DAY_CLOSE later
    source_id = sa.Column(BigId)
    note = sa.Column(sa.String(300))
    business_date = sa.Column(sa.Date, nullable=False)
    client_txn_id = sa.Column(ascii_char(36), nullable=False)
    created_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    created_at = created_at_column()


__all__ = [
    "AdjustmentReason",
    "BatchOrigin",
    "BatchStatus",
    "InventoryBatch",
    "LossReason",
    "LossType",
    "MovementType",
    "ReservationCloseReason",
    "ReservationStatus",
    "StockAdjustment",
    "StockLevel",
    "StockMovement",
    "StockReservation",
    "WastageEntry",
]
