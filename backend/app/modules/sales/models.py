"""Walk-in sale, payment and document-number models (docs/DATABASE_DESIGN.md §5.8, §5.9).

* ``walkin_sales`` / ``walkin_sale_items``: a completed counter sale with the price,
  preparation and discount terms of every line snapshotted (CR-42), so later price changes
  never touch it. Sales are voided, never deleted; a voided receipt keeps its number.
* ``payments``: money received - for a walk-in sale or a credit repayment (exactly one
  target, design D7). Cash, UPI (stall's own ID) or bank transfer; no gateway.
* ``document_sequences``: gapless receipt numbers per stall and financial year (BR-M11-7).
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


def _in(values) -> str:
    return "(" + ",".join(f"'{v}'" for v in values) + ")"


class SaleStatus:
    COMPLETED = "COMPLETED"
    VOIDED = "VOIDED"
    ALL = (COMPLETED, VOIDED)


class PaymentMethod:
    CASH = "CASH"
    UPI = "UPI_DIRECT"  # the stall's own UPI ID / QR; confirmed by staff
    BANK = "BANK"
    ALL = (CASH, UPI, BANK)
    # Not a payment: the part of a sale put on the customer's credit account (M14).
    CREDIT = "CREDIT"


class PaymentStatus:
    RECORDED = "RECORDED"
    VOIDED = "VOIDED"
    ALL = (RECORDED, VOIDED)


class WalkinSale(db.Model):
    __tablename__ = "walkin_sales"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "id"),
        sa.UniqueConstraint("stall_id", "receipt_number", name="uk_walkin_sales_receipt"),
        sa.UniqueConstraint("stall_id", "client_txn_id", name="uk_walkin_sales_txn"),
        sa.Index("ix_walkin_sales_stall_date", "stall_id", "business_date", "status"),
        sa.Index("ix_walkin_sales_customer", "stall_customer_id", "business_date"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(
            ["stall_id", "stall_customer_id"], ["stall_customers.stall_id", "stall_customers.id"]
        ),
        sa.CheckConstraint(f"status IN {_in(SaleStatus.ALL)}", name="status"),
        sa.CheckConstraint(
            "items_amount >= 0 AND prep_amount >= 0 AND discount_amount >= 0"
            " AND total_amount >= 0 AND paid_amount >= 0 AND credit_amount >= 0"
            " AND rounding_amount > -1 AND rounding_amount < 1"
            " AND discount_amount <= items_amount + prep_amount"
            " AND paid_amount + credit_amount = total_amount"
            " AND total_amount = items_amount + prep_amount - discount_amount + rounding_amount",
            name="amounts",
        ),
        sa.CheckConstraint(
            "credit_amount = 0 OR stall_customer_id IS NOT NULL", name="credit_customer"
        ),
        sa.CheckConstraint(
            "(status = 'VOIDED') = (voided_at IS NOT NULL AND voided_by IS NOT NULL"
            " AND void_reason IS NOT NULL)",
            name="voided",
        ),
        sa.CheckConstraint(
            "discount_amount = 0 OR (discount_reason IS NOT NULL AND discount_by IS NOT NULL)",
            name="discount_reason",
        ),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    # Assigned last in the sale's transaction (gapless, BR-M11-7).
    receipt_number = sa.Column(sa.String(30))
    stall_customer_id = sa.Column(BigId)
    status: Mapped[str] = mapped_column(
        sa.String(10), nullable=False, default=SaleStatus.COMPLETED, server_default="COMPLETED"
    )
    items_amount = sa.Column(Money, nullable=False)
    prep_amount = sa.Column(Money, nullable=False, default=0, server_default="0.00")
    discount_amount = sa.Column(Money, nullable=False, default=0, server_default="0.00")
    discount_reason = sa.Column(sa.String(200))
    discount_by = sa.Column(BigId, sa.ForeignKey("users.id"))
    rounding_amount = sa.Column(sa.Numeric(4, 2), nullable=False, default=0, server_default="0")
    total_amount = sa.Column(Money, nullable=False)
    paid_amount = sa.Column(Money, nullable=False, default=0, server_default="0.00")
    credit_amount = sa.Column(Money, nullable=False, default=0, server_default="0.00")
    change_given = sa.Column(Money, nullable=False, default=0, server_default="0.00")
    note = sa.Column(sa.String(300))
    business_date = sa.Column(sa.Date, nullable=False)
    client_txn_id = sa.Column(ascii_char(36), nullable=False)  # idempotency key
    request_hash = sa.Column(ascii_char(64), nullable=False)  # same key, same request?
    created_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    voided_by = sa.Column(BigId, sa.ForeignKey("users.id"))
    voided_at = sa.Column(DateTime6)
    void_reason = sa.Column(sa.String(200))
    created_at = created_at_column()
    updated_at = updated_at_column()


class WalkinSaleItem(db.Model):
    """One line, with its pricing terms frozen at sale time (BR-M11-1, CR-42)."""

    __tablename__ = "walkin_sale_items"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "id"),
        sa.UniqueConstraint("walkin_sale_id", "line_no"),
        sa.Index("ix_walkin_sale_items_product", "product_id"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(
            ["stall_id", "walkin_sale_id"], ["walkin_sales.stall_id", "walkin_sales.id"]
        ),
        sa.ForeignKeyConstraint(["stall_id", "product_id"], ["products.stall_id", "products.id"]),
        sa.ForeignKeyConstraint(
            ["stall_id", "product_preparation_id"],
            ["product_preparations.stall_id", "product_preparations.id"],
        ),
        sa.ForeignKeyConstraint(
            ["stall_id", "product_price_id"], ["product_prices.stall_id", "product_prices.id"]
        ),
        sa.CheckConstraint(
            "quantity > 0 AND billed_qty > 0 AND unit_price > 0 AND list_unit_price > 0"
            " AND unit_price <= list_unit_price"
            " AND (unit_price = list_unit_price"
            "      OR (price_override_by IS NOT NULL AND price_override_reason IS NOT NULL))"
            " AND (actual_net_g IS NULL OR actual_net_g <= quantity)"
            " AND item_amount >= 0 AND prep_amount >= 0"
            " AND line_amount = item_amount + prep_amount",
            name="line",
        ),
    )

    id = pk_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    walkin_sale_id = sa.Column(BigId, nullable=False)
    line_no = sa.Column(sa.SmallInteger, nullable=False)
    product_id = sa.Column(BigId, nullable=False)
    product_preparation_id = sa.Column(BigId)
    product_price_id = sa.Column(BigId, nullable=False)  # the price row at sale time
    product_name_snapshot = sa.Column(sa.JSON, nullable=False)
    preparation_code = sa.Column(sa.String(40))
    sale_unit: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    billing_basis: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    stock_unit: Mapped[str] = mapped_column(sa.String(2), nullable=False)
    quantity = sa.Column(IntId, nullable=False)  # gross grams or pieces taken from stock
    pieces = sa.Column(IntId)  # PIECE_WEIGHED: pieces weighed
    actual_net_g = sa.Column(IntId)  # NET basis: cleaned weight
    billed_qty = sa.Column(IntId, nullable=False)  # grams (gross or net) or pieces
    list_unit_price = sa.Column(Money, nullable=False)
    unit_price = sa.Column(Money, nullable=False)  # applied, after bargaining
    price_override_by = sa.Column(BigId, sa.ForeignKey("users.id"))
    price_override_reason = sa.Column(sa.String(200))
    prep_charge_type: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    prep_charge_amount = sa.Column(Money, nullable=False)
    item_amount = sa.Column(Money, nullable=False)
    prep_amount = sa.Column(Money, nullable=False)
    line_amount = sa.Column(Money, nullable=False)
    note = sa.Column(sa.String(200))
    unrecorded_stock_added = sa.Column(IntId, nullable=False, default=0, server_default="0")


class Payment(db.Model):
    """Money received (design D7): for exactly one walk-in sale or credit account."""

    __tablename__ = "payments"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "id"),
        sa.UniqueConstraint("stall_id", "client_txn_id", name="uk_payments_txn"),
        sa.Index("ix_payments_daily", "stall_id", "business_date", "method", "status"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(
            ["stall_id", "walkin_sale_id"], ["walkin_sales.stall_id", "walkin_sales.id"]
        ),
        sa.ForeignKeyConstraint(
            ["stall_id", "credit_account_id"], ["credit_accounts.stall_id", "credit_accounts.id"]
        ),
        sa.CheckConstraint(
            "(walkin_sale_id IS NOT NULL) + (credit_account_id IS NOT NULL) = 1", name="target"
        ),
        sa.CheckConstraint("amount > 0", name="amount"),
        sa.CheckConstraint(f"method IN {_in(PaymentMethod.ALL)}", name="method"),
        sa.CheckConstraint(f"status IN {_in(PaymentStatus.ALL)}", name="status"),
        sa.CheckConstraint("upi_utr IS NULL OR upi_utr REGEXP '^[0-9]{12}$'", name="utr"),
        sa.CheckConstraint(
            "tendered_amount IS NULL OR (method = 'CASH' AND tendered_amount >= amount)",
            name="tendered",
        ),
        sa.CheckConstraint(
            "(status = 'VOIDED') = (voided_at IS NOT NULL AND voided_by IS NOT NULL)",
            name="voided",
        ),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    walkin_sale_id = sa.Column(BigId)
    credit_account_id = sa.Column(BigId)
    method: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    amount = sa.Column(Money, nullable=False)
    tendered_amount = sa.Column(Money)  # cash handed over; change = tendered - amount
    upi_utr = sa.Column(mysql.VARCHAR(22, charset="ascii", collation="ascii_bin"))
    reference = sa.Column(sa.String(60))
    status: Mapped[str] = mapped_column(
        sa.String(10), nullable=False, default=PaymentStatus.RECORDED, server_default="RECORDED"
    )
    received_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    received_at = sa.Column(DateTime6, nullable=False)
    business_date = sa.Column(sa.Date, nullable=False)
    client_txn_id = sa.Column(ascii_char(36), nullable=False)
    voided_by = sa.Column(BigId, sa.ForeignKey("users.id"))
    voided_at = sa.Column(DateTime6)
    void_reason = sa.Column(sa.String(200))
    created_at = created_at_column()


class DocumentSequence(db.Model):
    """Gapless numbers (DATABASE_DESIGN §8.9): locked FOR UPDATE and taken last in the
    transaction, so a failed sale rolls its number back."""

    __tablename__ = "document_sequences"

    scope_type = sa.Column(sa.String(8), primary_key=True)  # STALL | PLATFORM
    scope_id = sa.Column(BigId, primary_key=True, autoincrement=False)
    doc_type = sa.Column(sa.String(16), primary_key=True)  # WALKIN, ...
    period_key = sa.Column(sa.String(10), primary_key=True)  # '2026-27' (financial year)
    last_no = sa.Column(IntId, nullable=False, default=0, server_default="0")
    updated_at = updated_at_column()


__all__ = [
    "DocumentSequence",
    "Payment",
    "PaymentMethod",
    "PaymentStatus",
    "SaleStatus",
    "WalkinSale",
    "WalkinSaleItem",
]
