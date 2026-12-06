"""Stall customer and credit models (docs/DATABASE_DESIGN.md §5.6, §5.9).

* ``stall_customers``: the stall's own record of a customer (BR-M13-1/3). Never shared
  with other stalls; the phone number is unique within the stall (BR-M13-7).
* ``credit_accounts``: optional credit per customer: limit, settlement cycle, grace days
  and a cached balance that always equals the sum of the ledger (BR-M14-1).
* ``credit_transactions``: the immutable credit ledger (MySQL triggers reject UPDATE and
  DELETE). Corrections are REVERSAL rows.

All rows carry ``tenant_id`` and ``stall_id`` and reference their parents with composite
foreign keys, so MySQL itself refuses a row that links two stalls' data.
"""

from __future__ import annotations

from typing import ClassVar

import sqlalchemy as sa
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.models_common import (
    BigId,
    DateTime6,
    created_at_column,
    pk_column,
    public_id_column,
    updated_at_column,
)

Money = sa.Numeric(12, 2)


def _in(values) -> str:
    return "(" + ",".join(f"'{v}'" for v in values) + ")"


class CustomerType:
    HOUSEHOLD = "HOUSEHOLD"
    HOTEL = "HOTEL"
    RESTAURANT = "RESTAURANT"
    CATERER = "CATERER"
    RETAILER = "RETAILER"
    OTHER = "OTHER"
    ALL = (HOUSEHOLD, HOTEL, RESTAURANT, CATERER, RETAILER, OTHER)


class CustomerStatus:
    ACTIVE = "ACTIVE"
    BLOCKED = "BLOCKED"  # no credit, no online orders at this stall (M13-F6)
    INACTIVE = "INACTIVE"  # archived: not offered for new sales
    ALL = (ACTIVE, BLOCKED, INACTIVE)


class CustomerSource:
    MANUAL = "MANUAL"
    WALKIN = "WALKIN"
    ONLINE = "ONLINE"
    ALL = (MANUAL, WALKIN, ONLINE)


class SettlementCycle:
    WEEKLY = "WEEKLY"
    FORTNIGHTLY = "FORTNIGHTLY"
    MONTHLY = "MONTHLY"
    NONE = "NONE"
    ALL = (WEEKLY, FORTNIGHTLY, MONTHLY, NONE)
    DAYS: ClassVar[dict[str, int | None]] = {WEEKLY: 7, FORTNIGHTLY: 14, MONTHLY: 30, NONE: None}


class CreditStatus:
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"  # no new credit sales; repayments still accepted
    CLOSED = "CLOSED"  # only with a zero balance
    ALL = (ACTIVE, SUSPENDED, CLOSED)


class CreditTxnType:
    SALE = "SALE"  # + customer owes more
    REPAYMENT = "REPAYMENT"  # -
    WRITE_OFF = "WRITE_OFF"  # - bad debt (owner)
    REVERSAL = "REVERSAL"  # opposite of the row it reverses (void)
    ALL = (SALE, REPAYMENT, WRITE_OFF, REVERSAL)


class StallCustomer(db.Model):
    __tablename__ = "stall_customers"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "id"),
        sa.UniqueConstraint("stall_id", "phone_e164", name="uk_stall_customers_phone"),
        sa.UniqueConstraint("stall_id", "user_id", name="uk_stall_customers_user"),
        sa.Index("ix_stall_customers_stall_id_name", "stall_id", "name"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.CheckConstraint(f"customer_type IN {_in(CustomerType.ALL)}", name="type"),
        sa.CheckConstraint(f"status IN {_in(CustomerStatus.ALL)}", name="status"),
        sa.CheckConstraint(f"source IN {_in(CustomerSource.ALL)}", name="source"),
        sa.CheckConstraint(
            "status <> 'BLOCKED' OR status_reason IS NOT NULL", name="blocked_reason"
        ),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    user_id = sa.Column(BigId, sa.ForeignKey("users.id"))  # linked platform customer (later)
    name: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    phone_e164 = sa.Column(sa.String(16))
    customer_type: Mapped[str] = mapped_column(
        sa.String(12), nullable=False, default=CustomerType.HOUSEHOLD, server_default="HOUSEHOLD"
    )
    address_line = sa.Column(sa.String(200))
    landmark = sa.Column(sa.String(120))
    locality = sa.Column(sa.String(120))
    pincode = sa.Column(sa.String(6))
    notes = sa.Column(sa.String(500))
    tags = sa.Column(sa.JSON)
    status: Mapped[str] = mapped_column(
        sa.String(10), nullable=False, default=CustomerStatus.ACTIVE, server_default="ACTIVE"
    )
    status_reason = sa.Column(sa.String(200))
    status_changed_by = sa.Column(BigId, sa.ForeignKey("users.id"))
    status_changed_at = sa.Column(DateTime6)
    source: Mapped[str] = mapped_column(sa.String(10), nullable=False)
    created_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    created_at = created_at_column()
    updated_at = updated_at_column()


class CreditAccount(db.Model):
    __tablename__ = "credit_accounts"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "id"),
        sa.UniqueConstraint("stall_customer_id"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(
            ["stall_id", "stall_customer_id"], ["stall_customers.stall_id", "stall_customers.id"]
        ),
        sa.CheckConstraint("credit_limit >= 0 AND credit_limit <= 1000000", name="limit"),
        sa.CheckConstraint(f"settlement_cycle IN {_in(SettlementCycle.ALL)}", name="cycle"),
        sa.CheckConstraint(f"status IN {_in(CreditStatus.ALL)}", name="status"),
        sa.CheckConstraint("grace_days <= 60", name="grace"),
        sa.CheckConstraint("status <> 'CLOSED' OR balance = 0", name="closed_balance"),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    stall_customer_id = sa.Column(BigId, nullable=False)
    credit_limit = sa.Column(Money, nullable=False)
    settlement_cycle: Mapped[str] = mapped_column(
        sa.String(12), nullable=False, default=SettlementCycle.MONTHLY, server_default="MONTHLY"
    )
    grace_days = sa.Column(sa.SmallInteger, nullable=False, default=7, server_default="7")
    status: Mapped[str] = mapped_column(
        sa.String(10), nullable=False, default=CreditStatus.ACTIVE, server_default="ACTIVE"
    )
    # + the customer owes the stall; - an advance. Always = SUM(credit_transactions.amount).
    balance = sa.Column(Money, nullable=False, default=0, server_default="0.00")
    version = sa.Column(sa.Integer, nullable=False, default=0, server_default="0")
    created_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    created_at = created_at_column()
    updated_at = updated_at_column()


class CreditTransaction(db.Model):
    """One immutable credit ledger entry (BR-M14-1)."""

    __tablename__ = "credit_transactions"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "id"),
        sa.UniqueConstraint("stall_id", "posting_key", name="uk_credit_transactions_posting"),
        sa.UniqueConstraint("reversal_of_id"),
        sa.Index("ix_credit_transactions_account", "credit_account_id", "id"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(
            ["stall_id", "credit_account_id"], ["credit_accounts.stall_id", "credit_accounts.id"]
        ),
        sa.ForeignKeyConstraint(
            ["stall_id", "walkin_sale_id"], ["walkin_sales.stall_id", "walkin_sales.id"]
        ),
        sa.ForeignKeyConstraint(["stall_id", "payment_id"], ["payments.stall_id", "payments.id"]),
        sa.ForeignKeyConstraint(["reversal_of_id"], ["credit_transactions.id"]),
        sa.CheckConstraint(f"txn_type IN {_in(CreditTxnType.ALL)}", name="type"),
        sa.CheckConstraint(
            "amount <> 0"
            " AND (txn_type <> 'SALE' OR (amount > 0 AND walkin_sale_id IS NOT NULL))"
            " AND (txn_type NOT IN ('REPAYMENT','WRITE_OFF') OR amount < 0)"
            " AND (txn_type <> 'REPAYMENT' OR payment_id IS NOT NULL)"
            " AND (txn_type <> 'REVERSAL' OR reversal_of_id IS NOT NULL)",
            name="sign",
        ),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    credit_account_id = sa.Column(BigId, nullable=False)
    txn_type: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    amount = sa.Column(Money, nullable=False)  # + increases what the customer owes
    balance_after = sa.Column(Money, nullable=False)
    walkin_sale_id = sa.Column(BigId)
    payment_id = sa.Column(BigId)
    reversal_of_id = sa.Column(BigId)
    limit_override_reason = sa.Column(sa.String(200))
    note = sa.Column(sa.String(300))
    posting_key = sa.Column(
        mysql.VARCHAR(120, charset="ascii", collation="ascii_bin"), nullable=False
    )
    business_date = sa.Column(sa.Date, nullable=False)
    created_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    created_at = created_at_column()


__all__ = [
    "CreditAccount",
    "CreditStatus",
    "CreditTransaction",
    "CreditTxnType",
    "CustomerSource",
    "CustomerStatus",
    "CustomerType",
    "SettlementCycle",
    "StallCustomer",
]
