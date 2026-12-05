"""Uploaded images (docs/DATABASE_DESIGN.md ``media``). Files live in object storage (local
disk in R1); the table holds metadata. ``uk_media_tenant_id_id`` lets other tables reference
media with a composite FK, so a stall can never point at another tenant's image."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.models_common import BigId, IntId, SmallId, created_at_column, pk_column, public_id_column


class Media(db.Model):
    __tablename__ = "media"
    __table_args__ = (
        sa.Index("ix_media_tenant_id", "tenant_id"),
        sa.UniqueConstraint("tenant_id", "id"),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, sa.ForeignKey("tenants.id"))  # NULL = platform media
    storage_key: Mapped[str] = mapped_column(sa.String(255), nullable=False, unique=True)
    content_type: Mapped[str] = mapped_column(sa.String(50), nullable=False)
    size_bytes = sa.Column("bytes", IntId, nullable=False)
    width = sa.Column(SmallId)
    height = sa.Column(SmallId)
    uploaded_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    created_at = created_at_column()
