"""Import every model so SQLAlchemy metadata (and Alembic autogenerate) sees all tables."""

from app.modules.auth.models import AuthSession, AuthToken, Locale, User
from app.modules.platform.models import AuditLog, OutboxMessage
from app.modules.tenancy.models import (
    MembershipPermission,
    Permission,
    Role,
    Tenant,
    TenantMembership,
    role_permissions,
)

__all__ = [
    "AuditLog",
    "AuthSession",
    "AuthToken",
    "Locale",
    "MembershipPermission",
    "OutboxMessage",
    "Permission",
    "Role",
    "Tenant",
    "TenantMembership",
    "User",
    "role_permissions",
]
