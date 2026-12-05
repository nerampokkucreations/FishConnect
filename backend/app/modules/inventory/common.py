"""Helpers shared by the inventory services."""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import select

from app.extensions import db
from app.modules.auth.models import User
from app.modules.platform.audit import write_audit
from app.modules.stalls.serializers import IST
from app.modules.tenancy.access import TenantContext


def today_ist() -> date:
    """The stall's business day (SRS New-4: calendar day in IST)."""
    return datetime.now(UTC).astimezone(IST).date()


def audit(ctx: TenantContext, actor: User, action: str, entity_type: str, entity, **kwargs):
    write_audit(
        action,
        entity_type=entity_type,
        entity_id=entity.id,
        entity_public_id=getattr(entity, "public_id", None),
        actor_user_id=actor.id,
        actor_role="OWNER" if ctx.is_owner else "EMPLOYEE",
        tenant_id=ctx.tenant_id,
        **kwargs,
    )


def users_brief(user_ids) -> dict[int, dict]:
    ids = {uid for uid in user_ids if uid is not None}
    if not ids:
        return {}
    rows = db.session.execute(
        select(User.id, User.public_id, User.full_name).where(User.id.in_(ids))
    ).all()
    return {row.id: {"id": row.public_id, "name": row.full_name} for row in rows}


def money_out(value) -> str | None:
    return None if value is None else f"{value:.2f}"


def cost_out(value) -> str | None:
    return None if value is None else f"{value:.4f}"
