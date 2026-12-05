"""Tenancy and access-control models (docs/DATABASE_DESIGN.md §5.3).

The ``stalls`` table and tenant status history arrive with stall onboarding (M01/M02).
In R1 one tenant has one stall, so the tenant is the isolation unit for access control.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.time import utcnow
from app.extensions import db
from app.models_common import (
    BigId,
    DateTime6,
    IntId,
    SmallId,
    created_at_column,
    pk_column,
    public_id_column,
    updated_at_column,
)


class TenantStatus:
    DRAFT = "DRAFT"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    CHANGES_REQUESTED = "CHANGES_REQUESTED"
    ACTIVE = "ACTIVE"
    REJECTED = "REJECTED"
    SUSPENDED = "SUSPENDED"
    CLOSED = "CLOSED"


class RoleCode:
    OWNER = "OWNER"
    EMPLOYEE = "EMPLOYEE"


class MembershipStatus:
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    INVITED = "INVITED"


class Tenant(db.Model):
    __tablename__ = "tenants"
    __table_args__ = (
        sa.Index("ix_tenants_status", "status"),
        sa.CheckConstraint(
            "status IN ('DRAFT','PENDING_APPROVAL','CHANGES_REQUESTED','ACTIVE','REJECTED',"
            "'SUSPENDED','CLOSED')",
            name="status",
        ),
    )

    id = pk_column()
    public_id = public_id_column()
    legal_name: Mapped[str] = mapped_column(sa.String(150), nullable=False)
    status: Mapped[str] = mapped_column(
        sa.String(20), nullable=False, default=TenantStatus.DRAFT, server_default="DRAFT"
    )
    plan_code: Mapped[str] = mapped_column(
        sa.String(30), nullable=False, default="PILOT", server_default="PILOT"
    )
    gstin = sa.Column(sa.CHAR(15))
    submitted_at = sa.Column(DateTime6)
    approved_at = sa.Column(DateTime6)
    suspended_at = sa.Column(DateTime6)
    created_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    created_at = created_at_column()
    updated_at = updated_at_column()


class Permission(db.Model):
    __tablename__ = "permissions"

    id = sa.Column(SmallId, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(sa.String(60), nullable=False, unique=True)
    scope: Mapped[str] = mapped_column(sa.String(10), nullable=False)  # TENANT | PLATFORM
    owner_only: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.text("0")
    )
    description: Mapped[str] = mapped_column(sa.String(200), nullable=False)


class Role(db.Model):
    __tablename__ = "roles"
    __table_args__ = (sa.UniqueConstraint("tenant_key", "code", name="uk_roles_tenant_key_code"),)

    id = sa.Column(IntId, primary_key=True, autoincrement=True)
    tenant_id = sa.Column(BigId, sa.ForeignKey("tenants.id"))  # NULL = system role
    code: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    tenant_key = sa.Column(BigId, sa.Computed("IFNULL(tenant_id, 0)", persisted=True))


role_permissions = sa.Table(
    "role_permissions",
    db.metadata,
    sa.Column("role_id", IntId, sa.ForeignKey("roles.id"), primary_key=True),
    sa.Column("permission_id", SmallId, sa.ForeignKey("permissions.id"), primary_key=True),
)


class TenantMembership(db.Model):
    __tablename__ = "tenant_memberships"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "user_id"),
        sa.UniqueConstraint("tenant_id", "id"),  # target of composite FKs (no cross-tenant links)
        sa.Index("ix_tenant_memberships_user_id_status", "user_id", "status"),
        sa.CheckConstraint("status IN ('ACTIVE','INACTIVE','INVITED')", name="status"),
    )

    id = pk_column()
    public_id = public_id_column()
    tenant_id = sa.Column(BigId, sa.ForeignKey("tenants.id"), nullable=False)
    user_id = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    role_id = sa.Column(IntId, sa.ForeignKey("roles.id"), nullable=False)
    status: Mapped[str] = mapped_column(
        sa.String(12), nullable=False, default=MembershipStatus.ACTIVE, server_default="ACTIVE"
    )
    created_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    created_at = created_at_column()
    updated_at = updated_at_column()


class MembershipPermission(db.Model):
    __tablename__ = "membership_permissions"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["tenant_id", "membership_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.id"],
        ),
    )

    tenant_id = sa.Column(BigId, nullable=False)
    membership_id = sa.Column(BigId, primary_key=True)
    permission_id = sa.Column(SmallId, sa.ForeignKey("permissions.id"), primary_key=True)
    granted_by = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    granted_at = sa.Column(
        DateTime6, nullable=False, default=utcnow, server_default=sa.text("CURRENT_TIMESTAMP(6)")
    )


class TenantStatusHistory(db.Model):
    """Every tenant status change with reviewer, reason and note (BR-M01-6)."""

    __tablename__ = "tenant_status_history"
    __table_args__ = (
        sa.Index("ix_tenant_status_history_tenant_id_created_at", "tenant_id", "created_at"),
    )

    id = pk_column()
    tenant_id = sa.Column(BigId, sa.ForeignKey("tenants.id"), nullable=False)
    from_status: Mapped[str | None] = mapped_column(sa.String(20))
    to_status: Mapped[str] = mapped_column(sa.String(20), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(sa.String(40))
    note: Mapped[str | None] = mapped_column(sa.String(1000))
    actor_user_id = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    created_at = created_at_column()
