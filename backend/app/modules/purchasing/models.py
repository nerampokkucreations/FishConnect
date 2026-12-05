"""Supplier and purchase models (docs/DATABASE_DESIGN.md §5.5).

Purchase lifecycle::

    DRAFT ─complete→ COMPLETED ─void→ VOID
      └─cancel→ CANCELLED

Only completion touches stock: in one transaction it creates a batch and an ARRIVAL
movement per line and updates ``stock_levels``. Drafts, cancelled purchases and failed
completions never change stock.

Deviations from the design document (see the migration docstring):
* status DRAFT / COMPLETED / VOID / CANCELLED instead of POSTED / VOID, with
  completed_at/by and voided_at/by.
* purchase_charges (transport, ice, commission, loading, other) is in R1 with a description.
* purchases.allocation_basis records how charges were spread over the lines.
* Payments (paid_amount, supplier_transactions, balances) arrive with supplier payments.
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

Money = sa.Numeric(12, 2)
UnitCost = sa.Numeric(12, 4)


class SupplierType:
    ALL = ("BOAT_OWNER", "AUCTIONEER", "WHOLESALER", "AGENT", "FARM", "OTHER")


class SourceType:
    ALL = ("HARBOUR", "AUCTION", "WHOLESALER", "OWN_BOAT", "FARM", "OTHER")


class PurchaseStatus:
    DRAFT = "DRAFT"
    COMPLETED = "COMPLETED"
    VOID = "VOID"
    CANCELLED = "CANCELLED"

    ALL = (DRAFT, COMPLETED, VOID, CANCELLED)


class ChargeType:
    ALL = ("TRANSPORT", "ICE", "COMMISSION", "LOADING", "OTHER")


class AllocationBasis:
    WEIGHT = "WEIGHT"
    VALUE = "VALUE"


def _in(values) -> str:
    return "(" + ",".join(f"'{v}'" for v in values) + ")"


class Supplier(db.Model):
    __tablename__ = "suppliers"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id"),
        sa.UniqueConstraint("tenant_id", "phone_e164", name="uk_suppliers_phone"),
        sa.Index("ix_suppliers_tenant_id_is_active_name", "tenant_id", "is_active", "name"),
        sa.CheckConstraint(f"supplier_type IN {_in(SupplierType.ALL)}", name="type"),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, sa.ForeignKey("tenants.id"), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    supplier_type: Mapped[str] = mapped_column(
        sa.String(20), nullable=False, default="OTHER", server_default="OTHER"
    )
    phone_e164: Mapped[str | None] = mapped_column(sa.String(16))
    location_text: Mapped[str | None] = mapped_column(sa.String(200))
    notes: Mapped[str | None] = mapped_column(sa.String(500))
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    created_at = created_at_column()
    updated_at = updated_at_column()


class Purchase(db.Model):
    __tablename__ = "purchases"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "id"),
        sa.UniqueConstraint("stall_id", "client_txn_id", name="uk_purchases_txn"),
        sa.Index("ix_purchases_stall_id_business_date", "stall_id", "business_date"),
        sa.Index("ix_purchases_supplier_id_business_date", "supplier_id", "business_date"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(
            ["tenant_id", "supplier_id"], ["suppliers.tenant_id", "suppliers.id"]
        ),
        sa.CheckConstraint(f"source_type IN {_in(SourceType.ALL)}", name="source"),
        sa.CheckConstraint(f"status IN {_in(PurchaseStatus.ALL)}", name="status"),
        sa.CheckConstraint("allocation_basis IN ('WEIGHT','VALUE')", name="basis"),
        sa.CheckConstraint(
            "items_amount >= 0 AND charges_amount >= 0 "
            "AND total_amount = items_amount + charges_amount",
            name="totals",
        ),
        sa.CheckConstraint(
            "supplier_id IS NOT NULL OR supplier_name_text IS NOT NULL", name="supplier"
        ),
        sa.CheckConstraint(
            "(status IN ('DRAFT','CANCELLED') AND completed_at IS NULL) "
            "OR (status IN ('COMPLETED','VOID') AND completed_at IS NOT NULL)",
            name="completed",
        ),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    supplier_id = sa.Column(BigId)
    supplier_name_text: Mapped[str | None] = mapped_column(sa.String(120))  # free text
    source_type: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    arrived_at = sa.Column(DateTime6, nullable=False)
    business_date = sa.Column(sa.Date, nullable=False)  # the purchase date (IST)
    supplier_bill_no: Mapped[str | None] = mapped_column(sa.String(40))
    allocation_basis: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    items_amount = sa.Column(Money, nullable=False, default=0, server_default="0.00")
    charges_amount = sa.Column(Money, nullable=False, default=0, server_default="0.00")
    total_amount = sa.Column(Money, nullable=False, default=0, server_default="0.00")
    status: Mapped[str] = mapped_column(
        sa.String(10), nullable=False, default=PurchaseStatus.DRAFT, server_default="DRAFT"
    )
    client_txn_id = sa.Column(ascii_char(36), nullable=False)  # idempotency key
    note: Mapped[str | None] = mapped_column(sa.String(500))
    void_reason: Mapped[str | None] = mapped_column(sa.String(200))
    created_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    completed_by = sa.Column(BigId, sa.ForeignKey("users.id"))
    completed_at = sa.Column(DateTime6)
    voided_by = sa.Column(BigId, sa.ForeignKey("users.id"))
    voided_at = sa.Column(DateTime6)
    created_at = created_at_column()
    updated_at = updated_at_column()


class PurchaseItem(db.Model):
    __tablename__ = "purchase_items"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "id"),
        sa.Index("ix_purchase_items_purchase_id", "purchase_id"),
        sa.Index("ix_purchase_items_product_id", "product_id"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(
            ["stall_id", "purchase_id"], ["purchases.stall_id", "purchases.id"]
        ),
        sa.ForeignKeyConstraint(["stall_id", "product_id"], ["products.stall_id", "products.id"]),
        sa.CheckConstraint(
            "quantity > 0 AND quantity <= 2000000 AND rate >= 0 AND amount >= 0 "
            "AND allocated_charges >= 0 AND (landed_unit_cost IS NULL OR landed_unit_cost >= 0)",
            name="values",
        ),
    )

    id = pk_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    purchase_id = sa.Column(BigId, nullable=False)
    product_id = sa.Column(BigId, nullable=False)
    line_no = sa.Column(mysql.SMALLINT(unsigned=True), nullable=False)
    quantity = sa.Column(IntId, nullable=False)  # grams or pieces (product.stock_unit)
    rate = sa.Column(Money, nullable=False)  # per kg / per piece
    amount = sa.Column(Money, nullable=False)
    allocated_charges = sa.Column(Money, nullable=False, default=0, server_default="0.00")
    landed_unit_cost = sa.Column(UnitCost)  # per kg / per piece, set on completion
    quality_note: Mapped[str | None] = mapped_column(sa.String(200))


class PurchaseCharge(db.Model):
    __tablename__ = "purchase_charges"
    __table_args__ = (
        sa.Index("ix_purchase_charges_purchase_id", "purchase_id"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(
            ["stall_id", "purchase_id"], ["purchases.stall_id", "purchases.id"]
        ),
        sa.CheckConstraint(f"charge_type IN {_in(ChargeType.ALL)}", name="type"),
        sa.CheckConstraint("amount >= 0", name="amount"),
    )

    id = pk_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    purchase_id = sa.Column(BigId, nullable=False)
    charge_type: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    description: Mapped[str | None] = mapped_column(sa.String(120))
    amount = sa.Column(Money, nullable=False)


__all__ = [
    "AllocationBasis",
    "ChargeType",
    "Purchase",
    "PurchaseCharge",
    "PurchaseItem",
    "PurchaseStatus",
    "SourceType",
    "Supplier",
    "SupplierType",
]
