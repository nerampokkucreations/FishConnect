"""Pricing and preparation models (docs/DATABASE_DESIGN.md §5.1, §5.4).

* ``preparation_styles`` (+ translations): platform master data - Whole, Cleaned, Curry cut
  ... - entered by the super admin. Nothing is seeded in code.
* ``product_preparations``: a stall's options per product - charge type and amount,
  expected yield, default flag, online / walk-in availability.
* ``product_prices``: immutable price history (MySQL triggers reject UPDATE and DELETE).
  An order keeps the id of the price row it was placed at, so its price never changes.
* ``daily_price_confirmations``: today's published price per product (CR-26).

Every stall table carries ``tenant_id``/``stall_id`` and references
``stalls(tenant_id, id)`` and ``products(stall_id, id)`` with composite foreign keys.
"""

from __future__ import annotations

import sqlalchemy as sa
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

Money = sa.Numeric(12, 2)
Percent = sa.Numeric(5, 2)


class ChargeType:
    NONE = "NONE"
    PER_KG_GROSS = "PER_KG_GROSS"  # x gross weight
    PER_PIECE = "PER_PIECE"  # x pieces
    FLAT_PER_LINE = "FLAT_PER_LINE"
    ALL = (NONE, PER_KG_GROSS, PER_PIECE, FLAT_PER_LINE)


class PreparationStyle(db.Model):
    __tablename__ = "preparation_styles"
    __table_args__ = (
        sa.CheckConstraint("default_yield_pct >= 20 AND default_yield_pct <= 100", name="yield"),
        sa.CheckConstraint("is_whole = 0 OR default_yield_pct = 100", name="whole"),
    )

    id = sa.Column(IntId, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(sa.String(40), nullable=False, unique=True)
    default_yield_pct = sa.Column(Percent, nullable=False, default=100, server_default="100.00")
    # Whole fish: nothing removed, yield is always 100% (BR-M10-2).
    is_whole: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.text("0")
    )
    sort_order = sa.Column(sa.SmallInteger, nullable=False, default=0, server_default="0")
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    created_at = created_at_column()
    updated_at = updated_at_column()


class PreparationStyleTranslation(db.Model):
    __tablename__ = "preparation_style_translations"

    style_id = sa.Column(IntId, sa.ForeignKey("preparation_styles.id"), primary_key=True)
    locale = sa.Column(sa.String(8), sa.ForeignKey("locales.code"), primary_key=True)
    name: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    description = sa.Column(sa.String(300))


class ProductPreparation(db.Model):
    """A preparation option of one product (SRS CR-08, M10-F2). Rows are never deleted:
    an option that is removed is deactivated, so orders can still refer to it."""

    __tablename__ = "product_preparations"
    __table_args__ = (
        sa.UniqueConstraint("product_id", "preparation_style_id"),
        sa.UniqueConstraint("stall_id", "id"),
        # At most one active default per product, enforced by MySQL (a UNIQUE index
        # ignores NULLs, so only the active default row has a key).
        sa.UniqueConstraint("default_key", name="uk_product_preparations_default"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(["stall_id", "product_id"], ["products.stall_id", "products.id"]),
        sa.CheckConstraint(
            "charge_type IN ('NONE','PER_KG_GROSS','PER_PIECE','FLAT_PER_LINE')", name="type"
        ),
        sa.CheckConstraint(
            "charge_amount >= 0 AND (charge_type <> 'NONE' OR charge_amount = 0)", name="charge"
        ),
        sa.CheckConstraint("expected_yield_pct >= 20 AND expected_yield_pct <= 100", name="yield"),
        sa.CheckConstraint("available_online = 1 OR available_walkin = 1", name="channel"),
    )

    id = pk_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    product_id = sa.Column(BigId, nullable=False)
    preparation_style_id = sa.Column(IntId, sa.ForeignKey("preparation_styles.id"), nullable=False)
    charge_type: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default=ChargeType.NONE, server_default="NONE"
    )
    charge_amount = sa.Column(Money, nullable=False, default=0, server_default="0.00")
    expected_yield_pct = sa.Column(Percent, nullable=False, default=100, server_default="100.00")
    is_default: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.text("0")
    )
    available_online: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    available_walkin: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    default_key = sa.Column(
        BigId, sa.Computed("IF(is_default = 1 AND is_active = 1, product_id, NULL)", persisted=True)
    )
    created_at = created_at_column()
    updated_at = updated_at_column()


class ProductPrice(db.Model):
    """One price of one product from ``effective_from`` on. Immutable (CR-25, BR-C3)."""

    __tablename__ = "product_prices"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "id"),
        sa.Index("ix_product_prices_product_id_effective_from", "product_id", "effective_from"),
        sa.Index("ix_product_prices_stall_id_business_date", "stall_id", "business_date"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(["stall_id", "product_id"], ["products.stall_id", "products.id"]),
        sa.CheckConstraint("unit_price > 0 AND unit_price <= 100000", name="value"),
        sa.CheckConstraint("previous_price IS NULL OR previous_price > 0", name="previous"),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    product_id = sa.Column(BigId, nullable=False)
    unit_price = sa.Column(Money, nullable=False)  # per kg (G products) or per piece / pack
    previous_price = sa.Column(Money)
    effective_from = sa.Column(DateTime6, nullable=False)
    business_date = sa.Column(sa.Date, nullable=False)
    reason = sa.Column(sa.String(200))
    set_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    created_at = created_at_column()


class DailyPriceConfirmation(db.Model):
    """Today's published price of a product (CR-26, BR-M09-1). A product is published
    when this row exists for today, is not withdrawn and names the current price."""

    __tablename__ = "daily_price_confirmations"
    __table_args__ = (
        sa.Index(
            "ix_daily_price_confirmations_stall_id_business_date", "stall_id", "business_date"
        ),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(["stall_id", "product_id"], ["products.stall_id", "products.id"]),
        sa.ForeignKeyConstraint(
            ["stall_id", "product_price_id"], ["product_prices.stall_id", "product_prices.id"]
        ),
        sa.CheckConstraint(
            "(withdrawn_at IS NULL AND withdrawn_by IS NULL) OR "
            "(withdrawn_at IS NOT NULL AND withdrawn_by IS NOT NULL)",
            name="withdrawn",
        ),
    )

    product_id = sa.Column(BigId, primary_key=True, autoincrement=False)
    business_date = sa.Column(sa.Date, primary_key=True)
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    product_price_id = sa.Column(BigId, nullable=False)
    confirmed_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    confirmed_at = sa.Column(DateTime6, nullable=False)
    withdrawn_by = sa.Column(BigId, sa.ForeignKey("users.id"))
    withdrawn_at = sa.Column(DateTime6)


__all__ = [
    "ChargeType",
    "DailyPriceConfirmation",
    "PreparationStyle",
    "PreparationStyleTranslation",
    "ProductPreparation",
    "ProductPrice",
]
