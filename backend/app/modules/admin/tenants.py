"""Super-admin review of stall registrations (M01-F4, F7)."""

from __future__ import annotations

from sqlalchemy import select

from app.core.errors import NotFound
from app.core.ids import is_ulid
from app.extensions import db
from app.modules.auth.models import PlatformRole, User
from app.modules.stalls import onboarding
from app.modules.stalls.errors import SubmissionIncomplete
from app.modules.stalls.models import Stall, StallStatus
from app.modules.stalls.serializers import iso, stall_payload
from app.modules.tenancy.models import Tenant, TenantStatus, TenantStatusHistory

REJECT_REASONS = (
    "INCOMPLETE_INFORMATION",
    "INVALID_FSSAI",
    "LOCATION_UNVERIFIED",
    "DUPLICATE_STALL",
    "NOT_A_FISH_BUSINESS",
    "OTHER",
)
SUSPEND_REASONS = (
    "CUSTOMER_COMPLAINTS",
    "FOOD_SAFETY",
    "FRAUD_SUSPECTED",
    "POLICY_VIOLATION",
    "OWNER_REQUEST",
    "OTHER",
)


def _stall_of(tenant_id: int) -> Stall | None:
    return db.session.execute(select(Stall).where(Stall.tenant_id == tenant_id)).scalars().first()


def _owner_payload(owner: User | None) -> dict | None:
    if owner is None:
        return None
    return {
        "id": owner.public_id,
        "full_name": owner.full_name,
        "phone": owner.phone_e164,
        "email": owner.email,
        "email_verified": owner.email_verified_at is not None,
    }


def _summary(tenant: Tenant) -> dict:
    stall = _stall_of(tenant.id)
    return {
        "id": tenant.public_id,
        "legal_name": tenant.legal_name,
        "status": tenant.status,
        "submitted_at": iso(tenant.submitted_at),
        "approved_at": iso(tenant.approved_at),
        "stall": (
            {"id": stall.public_id, "slug": stall.slug, "code": stall.code, "status": stall.status}
            if stall
            else None
        ),
        "owner": _owner_payload(onboarding.owner_of(tenant.id)),
    }


def list_tenants(status: str, limit: int, offset: int) -> dict:
    order = (
        (Tenant.submitted_at, Tenant.id)
        if status == TenantStatus.PENDING_APPROVAL  # review queue: oldest submission first
        else (Tenant.id,)
    )
    rows = (
        db.session.execute(
            select(Tenant)
            .where(Tenant.status == status)
            .order_by(*order)
            .limit(limit + 1)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return {"tenants": [_summary(t) for t in rows[:limit]], "has_more": len(rows) > limit}


def _get(public_id: str, *, lock: bool = False) -> Tenant:
    tenant = None
    if is_ulid(public_id):
        query = select(Tenant).where(Tenant.public_id == public_id)
        if lock:
            query = query.with_for_update()
        tenant = db.session.execute(query).scalar_one_or_none()
    if tenant is None:
        raise NotFound("Business not found.")
    return tenant


def tenant_detail(public_id: str) -> dict:
    tenant = _get(public_id)
    stall = _stall_of(tenant.id)
    history = db.session.execute(
        select(TenantStatusHistory, User)
        .join(User, User.id == TenantStatusHistory.actor_user_id)
        .where(TenantStatusHistory.tenant_id == tenant.id)
        .order_by(TenantStatusHistory.id)
    ).all()
    return {
        **_summary(tenant),
        "gstin": stall.gstin if stall else None,
        "stall": stall_payload(stall, include_private=True) if stall else None,
        "checklist": onboarding.checklist(tenant),
        "history": [
            {
                "from_status": h.from_status,
                "to_status": h.to_status,
                "reason_code": h.reason_code,
                "note": h.note,
                "by": actor.full_name,
                "at": iso(h.created_at),
            }
            for h, actor in history
        ],
    }


def decide(actor: User, public_id: str, to_status: str, *, reason_code=None, note=None) -> dict:
    tenant = _get(public_id, lock=True)
    if to_status == TenantStatus.ACTIVE and tenant.status == TenantStatus.PENDING_APPROVAL:
        missing = onboarding.missing_items(tenant)  # the profile may have changed since submit
        if missing:
            raise SubmissionIncomplete(details={"missing": [{"key": k} for k in missing]})
    history = onboarding.transition(
        tenant,
        to_status,
        actor,
        actor_role=PlatformRole.SUPER_ADMIN,
        reason_code=reason_code,
        note=note,
    )
    stall = _stall_of(tenant.id)
    if stall is not None and to_status == TenantStatus.ACTIVE and stall.status == StallStatus.DRAFT:
        stall.status = StallStatus.ACTIVE  # first approval puts the stall online
    onboarding.notify_owner(tenant, history)
    db.session.commit()
    return _summary(tenant)
