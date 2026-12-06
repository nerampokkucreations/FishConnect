"""Stall profile models (docs/DATABASE_DESIGN.md §5.1, §5.3).

Every stall-owned table carries ``tenant_id`` and references ``stalls(tenant_id, id)`` with a
composite foreign key, so the database itself rejects rows that mix tenants.

Deviations from the design document (see the migration docstring):
* stalls.status uses INACTIVE (owner-paused) instead of PAUSED.
* stall_photos is new: the gallery (up to 6 images) next to stalls.cover_media_id.
* stall_closures and stall_policies arrive with ordering (closures, billing policies).
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.models_common import (
    BigId,
    IntId,
    Point,
    SmallId,
    created_at_column,
    pk_column,
    public_id_column,
    updated_at_column,
)

Money = sa.Numeric(12, 2)


class StallStatus:
    DRAFT = "DRAFT"  # not yet approved
    ACTIVE = "ACTIVE"  # live (if the tenant is ACTIVE too)
    INACTIVE = "INACTIVE"  # paused by the owner
    CLOSED = "CLOSED"


class State(db.Model):
    __tablename__ = "states"

    id = sa.Column(SmallId, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(sa.CHAR(2), nullable=False, unique=True)
    gst_code: Mapped[str | None] = mapped_column(sa.CHAR(2))
    name_en: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    name_ml: Mapped[str | None] = mapped_column(sa.String(60))
    is_enabled: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.text("0")
    )


class District(db.Model):
    __tablename__ = "districts"
    __table_args__ = (sa.UniqueConstraint("state_id", "code"),)

    id = sa.Column(SmallId, primary_key=True, autoincrement=True)
    state_id = sa.Column(SmallId, sa.ForeignKey("states.id"), nullable=False)
    code: Mapped[str] = mapped_column(sa.String(10), nullable=False)
    name_en: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    name_ml: Mapped[str | None] = mapped_column(sa.String(60))
    is_enabled: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )


class Stall(db.Model):
    __tablename__ = "stalls"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id"),  # target of composite FKs
        sa.Index("sx_stalls_location", "location", mysql_prefix="SPATIAL"),
        sa.Index("ix_stalls_status_tenant_id", "status", "tenant_id"),
        sa.ForeignKeyConstraint(["tenant_id", "cover_media_id"], ["media.tenant_id", "media.id"]),
        sa.CheckConstraint("status IN ('DRAFT','ACTIVE','INACTIVE','CLOSED')", name="status"),
        sa.CheckConstraint(
            "fssai_number IS NULL OR fssai_number REGEXP '^[0-9]{14}$'", name="fssai"
        ),
        sa.CheckConstraint("pincode REGEXP '^[1-9][0-9]{5}$'", name="pincode"),
        sa.CheckConstraint(
            "min_order_delivery >= 0 AND min_order_pickup >= 0 "
            "AND (free_delivery_threshold IS NULL OR free_delivery_threshold >= 0)",
            name="money",
        ),
        sa.CheckConstraint("delivery_radius_m BETWEEN 500 AND 50000", name="radius"),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, sa.ForeignKey("tenants.id"), nullable=False)
    code: Mapped[str] = mapped_column(sa.String(12), nullable=False, unique=True)
    slug: Mapped[str] = mapped_column(sa.String(80), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default=StallStatus.DRAFT, server_default="DRAFT"
    )
    contact_phone: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    whatsapp_phone: Mapped[str | None] = mapped_column(sa.String(16))
    address_line1: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    address_line2: Mapped[str | None] = mapped_column(sa.String(200))
    landmark: Mapped[str | None] = mapped_column(sa.String(120))
    locality: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    district_id = sa.Column(SmallId, sa.ForeignKey("districts.id"), nullable=False)
    pincode: Mapped[str] = mapped_column(sa.CHAR(6), nullable=False)
    location = sa.Column(Point(), nullable=False)
    fssai_number: Mapped[str | None] = mapped_column(sa.CHAR(14))
    gstin: Mapped[str | None] = mapped_column(sa.CHAR(15))
    cover_media_id = sa.Column(BigId)
    pickup_enabled: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    delivery_enabled: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.text("0")
    )
    delivery_radius_m = sa.Column(IntId, nullable=False, default=3000, server_default="3000")
    min_order_delivery = sa.Column(Money, nullable=False, default=0, server_default="0.00")
    min_order_pickup = sa.Column(Money, nullable=False, default=0, server_default="0.00")
    free_delivery_threshold = sa.Column(Money)
    accepts_cash: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    accepts_upi: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    # Design D2: counter staff may add stock missing from the system during a walk-in
    # sale (flagged for owner review). Off: only staff with stock.adjust can.
    allow_unrecorded_stock_add: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    created_at = created_at_column()
    updated_at = updated_at_column()


class StallTranslation(db.Model):
    __tablename__ = "stall_translations"

    stall_id = sa.Column(BigId, sa.ForeignKey("stalls.id"), primary_key=True)
    locale = sa.Column(sa.String(8), sa.ForeignKey("locales.code"), primary_key=True)
    display_name: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    description: Mapped[str | None] = mapped_column(sa.String(1000))


class StallHours(db.Model):
    __tablename__ = "stall_hours"
    __table_args__ = (
        sa.Index("ix_stall_hours_stall_id_day_of_week", "stall_id", "day_of_week"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.CheckConstraint("day_of_week BETWEEN 1 AND 7 AND closes_at > opens_at", name="session"),
    )

    id = pk_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    day_of_week = sa.Column(mysql.TINYINT(unsigned=True), nullable=False)  # 1=Mon ... 7=Sun
    opens_at = sa.Column(sa.Time, nullable=False)
    closes_at = sa.Column(sa.Time, nullable=False)


class DeliveryFeeBand(db.Model):
    __tablename__ = "delivery_fee_bands"
    __table_args__ = (
        sa.UniqueConstraint("stall_id", "from_m"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.CheckConstraint("to_m > from_m AND fee >= 0", name="band"),
    )

    id = pk_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    from_m = sa.Column(IntId, nullable=False)
    to_m = sa.Column(IntId, nullable=False)
    fee = sa.Column(Money, nullable=False)


class StallPhoto(db.Model):
    """Gallery images (up to MAX_GALLERY_PHOTOS). The cover is stalls.cover_media_id."""

    __tablename__ = "stall_photos"
    __table_args__ = (
        sa.UniqueConstraint("media_id"),
        sa.Index("ix_stall_photos_stall_id_sort_order", "stall_id", "sort_order"),
        sa.ForeignKeyConstraint(["tenant_id", "stall_id"], ["stalls.tenant_id", "stalls.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "media_id"], ["media.tenant_id", "media.id"]),
    )

    id = pk_column()
    tenant_id = sa.Column(BigId, nullable=False)
    stall_id = sa.Column(BigId, nullable=False)
    media_id = sa.Column(BigId, nullable=False)
    sort_order = sa.Column(SmallId, nullable=False, default=0, server_default="0")
    created_at = created_at_column()


__all__ = [
    "DeliveryFeeBand",
    "District",
    "Stall",
    "StallHours",
    "StallPhoto",
    "StallStatus",
    "StallTranslation",
    "State",
]
