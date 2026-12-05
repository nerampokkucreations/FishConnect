"""Import every model so SQLAlchemy metadata (and Alembic autogenerate) sees all tables."""

from app.modules.auth.models import AuthSession, AuthToken, Locale, User
from app.modules.images.models import Media
from app.modules.platform.models import AuditLog, OutboxMessage
from app.modules.stalls.models import (
    DeliveryFeeBand,
    District,
    Stall,
    StallHours,
    StallPhoto,
    StallTranslation,
    State,
)
from app.modules.tenancy.models import (
    MembershipPermission,
    Permission,
    Role,
    Tenant,
    TenantMembership,
    TenantStatusHistory,
    role_permissions,
)

__all__ = [
    "AuditLog",
    "AuthSession",
    "AuthToken",
    "DeliveryFeeBand",
    "District",
    "Locale",
    "Media",
    "MembershipPermission",
    "OutboxMessage",
    "Permission",
    "Role",
    "Stall",
    "StallHours",
    "StallPhoto",
    "StallTranslation",
    "State",
    "Tenant",
    "TenantMembership",
    "TenantStatusHistory",
    "User",
    "role_permissions",
]
