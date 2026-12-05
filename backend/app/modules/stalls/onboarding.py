"""Stall onboarding lifecycle: completeness checklist, submission and status transitions.

Tenant status machine (BR-M01-2)::

    DRAFT ─submit→ PENDING_APPROVAL ─approve→ ACTIVE ─suspend→ SUSPENDED ─reactivate→ ACTIVE
                        │  ├─request changes→ CHANGES_REQUESTED ─submit→ PENDING_APPROVAL
                        │  └─reject→ REJECTED ─submit (after 7 days)→ PENDING_APPROVAL

Every transition writes ``tenant_status_history`` and an audit entry in the same
transaction, and the owner is emailed through the outbox (M01-F5).
"""

from __future__ import annotations

from datetime import timedelta

from flask import current_app
from sqlalchemy import func, select

from app.core.time import utcnow
from app.extensions import db
from app.modules.auth.models import User
from app.modules.catalog.models import Product
from app.modules.platform.audit import write_audit
from app.modules.platform.outbox import enqueue_email
from app.modules.stalls.errors import (
    EmailNotVerified,
    InvalidTransition,
    ResubmitTooSoon,
    SubmissionIncomplete,
)
from app.modules.stalls.models import Stall, StallHours, StallTranslation
from app.modules.tenancy.access import TenantContext
from app.modules.tenancy.models import (
    Role,
    RoleCode,
    Tenant,
    TenantMembership,
    TenantStatus,
    TenantStatusHistory,
)

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    TenantStatus.DRAFT: frozenset({TenantStatus.PENDING_APPROVAL}),
    TenantStatus.CHANGES_REQUESTED: frozenset({TenantStatus.PENDING_APPROVAL}),
    TenantStatus.REJECTED: frozenset({TenantStatus.PENDING_APPROVAL}),
    TenantStatus.PENDING_APPROVAL: frozenset(
        {TenantStatus.ACTIVE, TenantStatus.CHANGES_REQUESTED, TenantStatus.REJECTED}
    ),
    TenantStatus.ACTIVE: frozenset({TenantStatus.SUSPENDED}),
    TenantStatus.SUSPENDED: frozenset({TenantStatus.ACTIVE}),
}

CHECKLIST_LABELS = {
    "email_verified": "Verify the owner's email address",
    "stall_profile": "Stall name, contact, address and map location",
    "fssai_number": "FSSAI registration number",
    "cover_photo": "Stall photo",
    "opening_hours": "Opening hours",
    "fulfilment_mode": "Pickup or delivery",
    "active_product": "At least one active product",
}


def owner_of(tenant_id: int) -> User | None:
    return db.session.execute(
        select(User)
        .join(TenantMembership, TenantMembership.user_id == User.id)
        .join(Role, Role.id == TenantMembership.role_id)
        .where(TenantMembership.tenant_id == tenant_id, Role.code == RoleCode.OWNER)
    ).scalar_one_or_none()


def checklist(tenant: Tenant) -> list[dict]:
    """BR-M01-5 submission requirements."""
    owner = owner_of(tenant.id)
    stall = db.session.execute(select(Stall).where(Stall.tenant_id == tenant.id)).scalars().first()
    has_name = has_hours = has_product = False
    if stall is not None:
        has_name = (
            db.session.execute(
                select(StallTranslation.stall_id).where(
                    StallTranslation.stall_id == stall.id, StallTranslation.locale == "en"
                )
            ).first()
            is not None
        )
        has_hours = (
            db.session.execute(
                select(func.count(StallHours.id)).where(StallHours.stall_id == stall.id)
            ).scalar_one()
            > 0
        )
        has_product = (
            db.session.execute(
                select(Product.id).where(
                    Product.tenant_id == tenant.id,
                    Product.stall_id == stall.id,
                    Product.is_active.is_(True),
                )
            ).first()
            is not None
        )
    done = {
        "email_verified": bool(owner and owner.email_verified_at),
        "stall_profile": stall is not None and has_name,
        "fssai_number": bool(stall and stall.fssai_number),
        "cover_photo": bool(stall and stall.cover_media_id),
        "opening_hours": has_hours,
        "fulfilment_mode": bool(stall and (stall.pickup_enabled or stall.delivery_enabled)),
        "active_product": has_product,
    }
    return [{"key": k, "label": CHECKLIST_LABELS[k], "done": v} for k, v in done.items()]


def missing_items(tenant: Tenant) -> list[str]:
    return [item["key"] for item in checklist(tenant) if not item["done"]]


def last_decision(tenant_id: int) -> TenantStatusHistory | None:
    return db.session.execute(
        select(TenantStatusHistory)
        .where(TenantStatusHistory.tenant_id == tenant_id)
        .order_by(TenantStatusHistory.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def resubmit_available_at(tenant: Tenant):
    if tenant.status != TenantStatus.REJECTED:
        return None
    decision = last_decision(tenant.id)
    if decision is None:
        return None
    return decision.created_at + timedelta(days=current_app.config["RESUBMIT_COOLDOWN_DAYS"])


def transition(
    tenant: Tenant,
    to_status: str,
    actor: User,
    *,
    actor_role: str,
    reason_code: str | None = None,
    note: str | None = None,
) -> TenantStatusHistory:
    """Validate and apply a status change. The caller holds the tenant row lock and commits."""
    from_status = tenant.status
    if to_status not in ALLOWED_TRANSITIONS.get(from_status, frozenset()):
        raise InvalidTransition(details={"from": from_status, "to": to_status})
    now = utcnow()
    tenant.status = to_status
    if to_status == TenantStatus.PENDING_APPROVAL:
        tenant.submitted_at = now
    elif to_status == TenantStatus.ACTIVE and from_status == TenantStatus.PENDING_APPROVAL:
        tenant.approved_at = now
    elif to_status == TenantStatus.SUSPENDED:
        tenant.suspended_at = now
    elif to_status == TenantStatus.ACTIVE and from_status == TenantStatus.SUSPENDED:
        tenant.suspended_at = None
    history = TenantStatusHistory(
        tenant_id=tenant.id,
        from_status=from_status,
        to_status=to_status,
        reason_code=reason_code,
        note=note,
        actor_user_id=actor.id,
    )
    db.session.add(history)
    db.session.flush()
    write_audit(
        "tenant.status_changed",
        entity_type="tenant",
        entity_id=tenant.id,
        entity_public_id=tenant.public_id,
        tenant_id=tenant.id,
        actor_user_id=actor.id,
        actor_role=actor_role,
        before={"status": from_status},
        after={"status": to_status, "reason_code": reason_code},
        reason=note,
    )
    return history


def notify_owner(tenant: Tenant, history: TenantStatusHistory) -> None:
    owner = owner_of(tenant.id)
    if owner is None or not owner.email:
        return
    enqueue_email(
        recipient=owner.email,
        template_code=f"tenant.{history.to_status.lower()}",
        locale=owner.preferred_locale,
        payload={
            "name": owner.full_name,
            "business_name": tenant.legal_name,
            "status": history.to_status,
            "reason_code": history.reason_code,
            "note": history.note,
        },
        dedupe_key=f"tenant-status:{history.id}",
    )


def _lock_tenant(tenant_id: int) -> Tenant:
    return db.session.execute(
        select(Tenant).where(Tenant.id == tenant_id).with_for_update()
    ).scalar_one()


def submit_for_approval(ctx: TenantContext, actor: User) -> Tenant:
    tenant = _lock_tenant(ctx.tenant_id)
    if tenant.status == TenantStatus.PENDING_APPROVAL:
        db.session.rollback()
        return tenant  # ALREADY_SUBMITTED is idempotent: report the current status
    if tenant.status not in (
        TenantStatus.DRAFT,
        TenantStatus.CHANGES_REQUESTED,
        TenantStatus.REJECTED,
    ):
        raise InvalidTransition(details={"from": tenant.status, "to": "PENDING_APPROVAL"})
    opens_at = resubmit_available_at(tenant)
    if opens_at is not None and opens_at > utcnow():
        raise ResubmitTooSoon(details={"resubmit_available_at": opens_at.isoformat() + "Z"})
    if not actor.email_verified_at:
        raise EmailNotVerified()
    missing = missing_items(tenant)
    if missing:
        raise SubmissionIncomplete(
            details={"missing": [{"key": k, "label": CHECKLIST_LABELS[k]} for k in missing]}
        )
    transition(tenant, TenantStatus.PENDING_APPROVAL, actor, actor_role=ctx.role_code)
    db.session.commit()
    return tenant
