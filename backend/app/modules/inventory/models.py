"""Inventory models (docs/DATABASE_DESIGN.md §5.5).

* ``inventory_batches``: one lot per received purchase line (FIFO, lot cost).
* ``stock_levels``: one summary row per product - the row locked for stock decisions.
* ``stock_movements``: append-only ledger. MySQL triggers reject UPDATE and DELETE.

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
    PURCHASE_VOID = "PURCHASE_VOID"

    ALL = (
        "ARRIVAL",
        "SALE_WALKIN",
        "SALE_ONLINE",
        "WASTAGE",
        "ADJUSTMENT_PLUS",
        "ADJUSTMENT_MINUS",
        "UNRECORDED_ARRIVAL",
        "RETURN_TO_STOCK",
        "VOID_REVERSAL",
        "PURCHASE_VOID",
        "TRANSFER_IN",
        "TRANSFER_OUT",
    )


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


__all__ = [
    "BatchOrigin",
    "BatchStatus",
    "InventoryBatch",
    "MovementType",
    "StockLevel",
    "StockMovement",
]
