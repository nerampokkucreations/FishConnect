"""Tenant creation and employee management (SRS M03).

Every query here is scoped by the tenant from the server-resolved TenantContext; IDs from
the URL are only looked up *inside* that tenant, so another tenant's records return 404.
"""

from __future__ import annotations

import re
import secrets
import unicodedata

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.core.errors import BusinessRuleViolation, Conflict, NotFound, ValidationFailed
from app.core.security import generate_temporary_password, hash_password
from app.extensions import db
from app.modules.auth.models import PlatformRole, User, UserStatus
from app.modules.auth.tokens import revoke_user_sessions
from app.modules.platform.audit import write_audit
from app.modules.tenancy.access import TenantContext, granted_permissions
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
from app.modules.tenancy.permissions import OWNER_ONLY_CODES, TENANT_PERMISSION_CODES


class TenantExists(Conflict):
    code = "TENANT_EXISTS"
    message = "This account already owns a stall."


class PermissionNotGrantable(BusinessRuleViolation):
    code = "PERMISSION_NOT_GRANTABLE"
    message = "Some permissions can only be held by the stall owner."


class MobileInUse(Conflict):
    code = "MOBILE_IN_USE"
    message = "This mobile number already belongs to another account."


class SelfDeactivation(BusinessRuleViolation):
    code = "SELF_DEACTIVATION"
    message = "You can't change your own access."


class SharedAccount(BusinessRuleViolation):
    code = "SHARED_ACCOUNT"
    message = "This account is also used outside your stall, so its password can't be reset here."


def system_role(code: str) -> Role:
    return db.session.execute(
        select(Role).where(Role.tenant_id.is_(None), Role.code == code)
    ).scalar_one()


# ---------------------------------------------------------------- tenants


def create_owned_tenant(user: User, stall_name: str) -> Tenant:
    """R1: one owner account owns one tenant (BR-M01-1). The caller commits."""
    owner_role = system_role(RoleCode.OWNER)
    already_owner = db.session.execute(
        select(TenantMembership.id).where(
            TenantMembership.user_id == user.id, TenantMembership.role_id == owner_role.id
        )
    ).first()
    if already_owner:
        db.session.rollback()
        raise TenantExists()
    tenant = Tenant(legal_name=stall_name, status=TenantStatus.DRAFT, created_by=user.id)
    db.session.add(tenant)
    db.session.flush()
    db.session.add(
        TenantMembership(
            tenant_id=tenant.id,
            user_id=user.id,
            role_id=owner_role.id,
            status=MembershipStatus.ACTIVE,
            created_by=user.id,
        )
    )
    db.session.flush()
    write_audit(
        "tenant.created",
        entity_type="tenant",
        entity_id=tenant.id,
        entity_public_id=tenant.public_id,
        tenant_id=tenant.id,
        actor_user_id=user.id,
        actor_role="OWNER",
        after={"status": tenant.status, "legal_name": tenant.legal_name},
    )
    return tenant


# ---------------------------------------------------------------- employees


def _validate_grants(codes: list[str]) -> list[Permission]:
    requested = set(codes)
    unknown = sorted(requested - TENANT_PERMISSION_CODES)
    if unknown:
        raise ValidationFailed(
            details={"fields": {"permissions": [f"Unknown permission: {c}" for c in unknown]}}
        )
    not_grantable = sorted(requested & OWNER_ONLY_CODES)
    if not_grantable:
        raise PermissionNotGrantable(details={"permissions": not_grantable})
    perms = (
        db.session.execute(
            select(Permission).where(
                Permission.code.in_(requested),
                Permission.scope == "TENANT",
                Permission.owner_only.is_(False),
            )
        )
        .scalars()
        .all()
    )
    if len(perms) != len(requested):  # catalog and database out of sync: fail closed
        raise ValidationFailed(details={"fields": {"permissions": ["Permission not available."]}})
    return list(perms)


def _ascii_lower(value: str) -> str:
    return unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()


def generate_username(tenant_name: str, full_name: str) -> str:
    """BR-M03-7: ``<stallslug>.<firstname><n>``, globally unique, always contains a letter."""
    slug = re.sub(r"[^a-z0-9]", "", _ascii_lower(tenant_name))[:20] or "stall"
    words = full_name.split()
    first = re.sub(r"[^a-z]", "", _ascii_lower(words[0] if words else ""))[:20] or "staff"
    base = f"{slug}.{first}"
    taken = set(
        db.session.execute(select(User.username).where(User.username.like(f"{base}%")))
        .scalars()
        .all()
    )
    for n in range(1, 1000):
        candidate = f"{base}{n}"
        if candidate not in taken:
            return candidate
    return f"{base}{secrets.randbelow(10**6)}"


def _set_grants(ctx: TenantContext, membership_id: int, perms: list[Permission], actor: User):
    db.session.execute(
        delete(MembershipPermission).where(
            MembershipPermission.tenant_id == ctx.tenant_id,
            MembershipPermission.membership_id == membership_id,
        )
    )
    for perm in perms:
        db.session.add(
            MembershipPermission(
                tenant_id=ctx.tenant_id,
                membership_id=membership_id,
                permission_id=perm.id,
                granted_by=actor.id,
            )
        )


def employee_payload(membership: TenantMembership, user: User) -> dict:
    return {
        "id": membership.public_id,
        "user_id": user.public_id,
        "full_name": user.full_name,
        "username": user.username,
        "phone": user.phone_e164,
        "status": membership.status,
        "must_change_password": user.must_change_password,
        "last_login_at": user.last_login_at.isoformat() + "Z" if user.last_login_at else None,
        "permissions": sorted(granted_permissions(membership.id)),
    }


def _get_employee(ctx: TenantContext, membership_public_id: str):
    """Look up an employee membership inside the current tenant only. Owners and other
    tenants' memberships are reported as not found."""
    row = db.session.execute(
        select(TenantMembership, User)
        .join(User, User.id == TenantMembership.user_id)
        .join(Role, Role.id == TenantMembership.role_id)
        .where(
            TenantMembership.public_id == membership_public_id,
            TenantMembership.tenant_id == ctx.tenant_id,
            Role.code == RoleCode.EMPLOYEE,
        )
        .with_for_update(of=TenantMembership)
    ).first()
    if row is None:
        raise NotFound("Employee not found.")
    return row[0], row[1]


def _audit(ctx: TenantContext, actor: User, action: str, membership, **kwargs) -> None:
    write_audit(
        action,
        entity_type="tenant_membership",
        entity_id=membership.id,
        entity_public_id=membership.public_id,
        tenant_id=ctx.tenant_id,
        actor_user_id=actor.id,
        actor_role=ctx.role_code,
        **kwargs,
    )


def list_employees(ctx: TenantContext) -> list[dict]:
    rows = db.session.execute(
        select(TenantMembership, User)
        .join(User, User.id == TenantMembership.user_id)
        .join(Role, Role.id == TenantMembership.role_id)
        .where(TenantMembership.tenant_id == ctx.tenant_id, Role.code == RoleCode.EMPLOYEE)
        .order_by(TenantMembership.id)
    ).all()
    return [employee_payload(m, u) for m, u in rows]


def create_employee(ctx: TenantContext, actor: User, data: dict) -> tuple[dict, str]:
    """Returns the employee and the temporary password (shown once, never stored)."""
    perms = _validate_grants(data["permissions"])
    phone = data.get("phone")
    if phone and db.session.execute(select(User.id).where(User.phone_e164 == phone)).first():
        raise MobileInUse()
    temporary_password = generate_temporary_password()
    user = User(
        username=generate_username(ctx.tenant_name, data["full_name"]),
        phone_e164=phone,
        password_hash=hash_password(temporary_password),
        full_name=data["full_name"],
        preferred_locale=data["preferred_locale"],
        platform_role=PlatformRole.NONE,
        status=UserStatus.ACTIVE,
        must_change_password=True,
    )
    db.session.add(user)
    try:
        db.session.flush()
    except IntegrityError as exc:
        db.session.rollback()
        raise Conflict("Could not create the employee. Please retry.") from exc
    membership = TenantMembership(
        tenant_id=ctx.tenant_id,
        user_id=user.id,
        role_id=system_role(RoleCode.EMPLOYEE).id,
        status=MembershipStatus.ACTIVE,
        created_by=actor.id,
    )
    db.session.add(membership)
    db.session.flush()
    _set_grants(ctx, membership.id, perms, actor)
    db.session.flush()
    _audit(
        ctx,
        actor,
        "employee.created",
        membership,
        after={"username": user.username, "permissions": sorted(p.code for p in perms)},
    )
    payload = employee_payload(membership, user)
    db.session.commit()
    return payload, temporary_password


def update_permissions(ctx: TenantContext, actor: User, membership_id: str, codes) -> dict:
    membership, user = _get_employee(ctx, membership_id)
    perms = _validate_grants(codes)
    before = sorted(granted_permissions(membership.id))
    _set_grants(ctx, membership.id, perms, actor)
    db.session.flush()
    _audit(
        ctx,
        actor,
        "employee.permissions_changed",
        membership,
        before={"permissions": before},
        after={"permissions": sorted(p.code for p in perms)},
    )
    payload = employee_payload(membership, user)
    db.session.commit()
    return payload


def set_employee_status(
    ctx: TenantContext, actor: User, membership_id: str, *, active: bool, reason: str | None
) -> dict:
    if membership_id == ctx.membership_public_id:
        raise SelfDeactivation()
    membership, user = _get_employee(ctx, membership_id)
    before = membership.status
    membership.status = MembershipStatus.ACTIVE if active else MembershipStatus.INACTIVE
    if not active:
        # AC-M03-2: the employee's next request fails with 401; refresh tokens are revoked.
        revoke_user_sessions(user.id, "EMPLOYEE_DEACTIVATED")
    _audit(
        ctx,
        actor,
        "employee.activated" if active else "employee.deactivated",
        membership,
        before={"status": before},
        after={"status": membership.status},
        reason=reason,
    )
    payload = employee_payload(membership, user)
    db.session.commit()
    return payload


def reset_employee_password(ctx: TenantContext, actor: User, membership_id: str) -> str:
    membership, user = _get_employee(ctx, membership_id)
    other_memberships = db.session.execute(
        select(func.count(TenantMembership.id)).where(
            TenantMembership.user_id == user.id, TenantMembership.tenant_id != ctx.tenant_id
        )
    ).scalar_one()
    if user.platform_role != PlatformRole.NONE or other_memberships:
        raise SharedAccount()
    temporary_password = generate_temporary_password()
    user.password_hash = hash_password(temporary_password)
    user.must_change_password = True
    user.failed_login_count = 0
    user.locked_until = None
    revoke_user_sessions(user.id, "PASSWORD_RESET_BY_OWNER")
    _audit(ctx, actor, "employee.password_reset", membership)
    db.session.commit()
    return temporary_password
