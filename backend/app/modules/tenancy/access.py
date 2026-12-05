"""Tenant context and tenant permission checks.

The tenant a request acts on is resolved **only** from the caller's own active
memberships in the database. ``X-Tenant-ID`` (a tenant public ID) merely selects one of
those memberships when a user belongs to several; it can never grant access by itself.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any

from flask import g, request
from sqlalchemy import select

from app.core.errors import APIError, Forbidden
from app.extensions import db
from app.modules.auth.access import current_user, is_unsafe_request, login_required
from app.modules.auth.models import PlatformRole
from app.modules.tenancy.models import (
    MembershipPermission,
    MembershipStatus,
    Permission,
    Role,
    RoleCode,
    Tenant,
    TenantMembership,
    TenantStatus,
)

TENANT_HEADER = "X-Tenant-ID"
# REJECTED tenants keep access so the owner can fix the profile and resubmit (M01-F6).
_BLOCKED_STATUSES = frozenset({TenantStatus.CLOSED})


class NoTenantAccess(Forbidden):
    code = "NO_TENANT_ACCESS"
    message = "You don't have access to this stall."


class TenantSelectionRequired(APIError):
    status_code = 400
    code = "TENANT_SELECTION_REQUIRED"
    message = "Select a stall with the X-Tenant-ID header."


class TenantSuspended(Forbidden):
    code = "TENANT_SUSPENDED"
    message = "This stall is suspended. Changes are not allowed."


class TenantClosed(Forbidden):
    code = "TENANT_CLOSED"
    message = "This stall is closed."


@dataclass(frozen=True)
class TenantContext:
    tenant_id: int
    tenant_public_id: str
    tenant_name: str
    tenant_status: str
    membership_id: int
    membership_public_id: str
    role_code: str
    permissions: frozenset[str]

    @property
    def is_owner(self) -> bool:
        return self.role_code == RoleCode.OWNER

    def as_dict(self) -> dict:
        return {
            "tenant_id": self.tenant_public_id,
            "tenant_name": self.tenant_name,
            "tenant_status": self.tenant_status,
            "membership_id": self.membership_public_id,
            "role": self.role_code,
            "permissions": sorted(self.permissions),
        }


def _all_tenant_permissions() -> frozenset[str]:
    if "_tenant_permission_codes" not in g:
        g._tenant_permission_codes = frozenset(
            db.session.execute(select(Permission.code).where(Permission.scope == "TENANT"))
            .scalars()
            .all()
        )
    return g._tenant_permission_codes


def granted_permissions(membership_id: int) -> frozenset[str]:
    """Employee grants. owner_only permissions are excluded even if a row exists."""
    rows = db.session.execute(
        select(Permission.code)
        .join(MembershipPermission, MembershipPermission.permission_id == Permission.id)
        .where(
            MembershipPermission.membership_id == membership_id,
            Permission.scope == "TENANT",
            Permission.owner_only.is_(False),
        )
    )
    return frozenset(rows.scalars().all())


def memberships_for(user_id: int) -> list[TenantContext]:
    rows = db.session.execute(
        select(TenantMembership, Tenant, Role)
        .join(Tenant, Tenant.id == TenantMembership.tenant_id)
        .join(Role, Role.id == TenantMembership.role_id)
        .where(
            TenantMembership.user_id == user_id,
            TenantMembership.status == MembershipStatus.ACTIVE,
        )
        .order_by(TenantMembership.id)
    ).all()
    contexts = []
    for membership, tenant, role in rows:
        if role.code == RoleCode.OWNER:
            perms = _all_tenant_permissions()
        else:
            perms = granted_permissions(membership.id)
        contexts.append(
            TenantContext(
                tenant_id=tenant.id,
                tenant_public_id=tenant.public_id,
                tenant_name=tenant.legal_name,
                tenant_status=tenant.status,
                membership_id=membership.id,
                membership_public_id=membership.public_id,
                role_code=role.code,
                permissions=perms,
            )
        )
    return contexts


def has_active_membership(user_id: int) -> bool:
    return (
        db.session.execute(
            select(TenantMembership.id)
            .where(
                TenantMembership.user_id == user_id,
                TenantMembership.status == MembershipStatus.ACTIVE,
            )
            .limit(1)
        ).first()
        is not None
    )


def _resolve_tenant_context() -> TenantContext:
    user = current_user()
    if user.platform_role == PlatformRole.SUPER_ADMIN:
        # Platform operators never act inside a tenant through tenant APIs.
        raise NoTenantAccess()
    contexts = memberships_for(user.id)
    if not contexts:
        raise NoTenantAccess()
    selected = request.headers.get(TENANT_HEADER)
    if selected:
        matches = [c for c in contexts if c.tenant_public_id == selected]
        if not matches:
            raise NoTenantAccess()
        ctx = matches[0]
    elif len(contexts) == 1:
        ctx = contexts[0]
    else:
        raise TenantSelectionRequired(details={"tenants": [c.tenant_public_id for c in contexts]})
    if ctx.tenant_status in _BLOCKED_STATUSES:
        raise TenantClosed()
    if ctx.tenant_status == TenantStatus.SUSPENDED and is_unsafe_request():
        raise TenantSuspended()
    return ctx


def current_tenant() -> TenantContext:
    if "tenant_context" not in g:
        g.tenant_context = _resolve_tenant_context()
    return g.tenant_context


def tenant_member_required(fn: Callable) -> Callable:
    """Require an active membership of the selected tenant (any role)."""

    @wraps(fn)
    @login_required
    def wrapper(*args: Any, **kwargs: Any):
        current_tenant()
        return fn(*args, **kwargs)

    return wrapper


def require_tenant_permission(*codes: str) -> Callable:
    """Require every listed tenant permission in the selected tenant."""

    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        @login_required
        def wrapper(*args: Any, **kwargs: Any):
            ctx = current_tenant()
            missing = [code for code in codes if code not in ctx.permissions]
            if missing:
                raise Forbidden(details={"required_permissions": missing})
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def require_any_tenant_permission(*codes: str) -> Callable:
    """Require at least one of the listed tenant permissions in the selected tenant."""

    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        @login_required
        def wrapper(*args: Any, **kwargs: Any):
            ctx = current_tenant()
            if not any(code in ctx.permissions for code in codes):
                raise Forbidden(details={"required_any_of": list(codes)})
            return fn(*args, **kwargs)

        return wrapper

    return decorator


class OwnerOnly(Forbidden):
    code = "OWNER_ONLY"
    message = "Only the stall owner can do this."


def require_tenant_owner(fn: Callable) -> Callable:
    """Require the OWNER role in the selected tenant (actions that are not grantable)."""

    @wraps(fn)
    @login_required
    def wrapper(*args: Any, **kwargs: Any):
        if not current_tenant().is_owner:
            raise OwnerOnly()
        return fn(*args, **kwargs)

    return wrapper
