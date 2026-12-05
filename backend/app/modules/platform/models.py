"""Platform infrastructure tables: outbox (notification delivery) and audit trail.

DDL source: docs/DATABASE_DESIGN.md §5.11. Deviation: audit_logs.request_id is
VARCHAR(64) because request IDs are 32-char UUID hex or client-supplied (8-64 chars).
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.models_common import BigId, DateTime6, ascii_char, created_at_column, pk_column


class OutboxMessage(db.Model):
    __tablename__ = "outbox_messages"
    __table_args__ = (
        sa.Index("ix_outbox_messages_status_next_attempt_at", "status", "next_attempt_at"),
        sa.CheckConstraint("status IN ('PENDING','SENDING','SENT','FAILED')", name="status"),
    )

    id = pk_column()
    channel: Mapped[str] = mapped_column(sa.String(10), nullable=False)
    recipient: Mapped[str] = mapped_column(sa.String(254), nullable=False)
    template_code: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    locale: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    payload = sa.Column(sa.JSON, nullable=False)
    dedupe_key = sa.Column(mysql.VARCHAR(120, charset="ascii"), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(
        sa.String(10), nullable=False, default="PENDING", server_default="PENDING"
    )
    attempts = sa.Column(
        mysql.TINYINT(unsigned=True), nullable=False, default=0, server_default=sa.text("0")
    )
    next_attempt_at = sa.Column(DateTime6, nullable=False)
    last_error: Mapped[str | None] = mapped_column(sa.String(500))
    sent_at = sa.Column(DateTime6)
    created_at = created_at_column()


class AuditLog(db.Model):
    """Append-only (UPDATE/DELETE blocked by triggers). No FKs on purpose."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        sa.Index("ix_audit_logs_tenant_id_created_at", "tenant_id", "created_at"),
        sa.Index("ix_audit_logs_entity", "entity_type", "entity_id", "created_at"),
        sa.Index("ix_audit_logs_actor_user_id_created_at", "actor_user_id", "created_at"),
        sa.Index("ix_audit_logs_action_created_at", "action", "created_at"),
    )

    id = pk_column()
    tenant_id = sa.Column(BigId)
    stall_id = sa.Column(BigId)
    actor_user_id = sa.Column(BigId)  # NULL = SYSTEM
    actor_role: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    action: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    entity_type: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    entity_public_id = sa.Column(ascii_char(26))
    entity_id = sa.Column(BigId)
    before_data = sa.Column(sa.JSON)
    after_data = sa.Column(sa.JSON)
    reason: Mapped[str | None] = mapped_column(sa.String(300))
    ip_address = sa.Column(sa.VARBINARY(16))
    request_id = sa.Column(mysql.VARCHAR(64, charset="ascii"))
    prev_hash = sa.Column(ascii_char(64))
    row_hash = sa.Column(ascii_char(64))
    created_at = created_at_column()
