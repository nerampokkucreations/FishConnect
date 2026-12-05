from __future__ import annotations

from sqlalchemy import or_, select

from app.core.errors import BusinessRuleViolation, NotFound
from app.core.ids import is_ulid
from app.core.time import utcnow
from app.extensions import db
from app.modules.auth.models import PlatformRole, User, UserStatus
from app.modules.auth.schemas import normalize_phone
from app.modules.auth.tokens import revoke_user_sessions
from app.modules.platform.audit import write_audit


class ProtectedAccount(BusinessRuleViolation):
    code = "ADMIN_ACCOUNT_PROTECTED"
    message = "Super admin accounts can't be changed through the API."


def admin_user_payload(user: User) -> dict:
    return {
        "id": user.public_id,
        "full_name": user.full_name,
        "phone": user.phone_e164,
        "email": user.email,
        "username": user.username,
        "platform_role": user.platform_role,
        "status": user.status,
        "locked": bool(user.locked_until and user.locked_until > utcnow()),
        "created_at": user.created_at.isoformat() + "Z" if user.created_at else None,
    }


def search_users(q: str, limit: int) -> list[dict]:
    q = q.strip()
    conditions = [User.full_name.like(f"{_escape_like(q)}%"), User.email == q.lower()]
    if phone := normalize_phone(q):
        conditions.append(User.phone_e164 == phone)
    conditions.append(User.username == q.lower())
    if is_ulid(q):
        conditions.append(User.public_id == q)
    rows = db.session.execute(
        select(User).where(or_(*conditions)).order_by(User.id).limit(limit)
    ).scalars()
    return [admin_user_payload(u) for u in rows]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _target(public_id: str, actor: User) -> User:
    user = (
        db.session.execute(
            select(User).where(User.public_id == public_id).with_for_update()
        ).scalar_one_or_none()
        if is_ulid(public_id)
        else None
    )
    if user is None or user.status == UserStatus.DELETED:
        raise NotFound("User not found.")
    if user.id == actor.id or user.platform_role == PlatformRole.SUPER_ADMIN:
        raise ProtectedAccount()
    return user


def suspend_user(actor: User, public_id: str, reason: str) -> dict:
    user = _target(public_id, actor)
    before = user.status
    user.status = UserStatus.SUSPENDED
    revoke_user_sessions(user.id, "ACCOUNT_SUSPENDED")
    write_audit(
        "admin.user_suspended",
        entity_type="user",
        entity_id=user.id,
        entity_public_id=user.public_id,
        actor_user_id=actor.id,
        actor_role=PlatformRole.SUPER_ADMIN,
        before={"status": before},
        after={"status": user.status},
        reason=reason,
    )
    db.session.commit()
    return admin_user_payload(user)


def reactivate_user(actor: User, public_id: str, reason: str) -> dict:
    user = _target(public_id, actor)
    before = user.status
    user.status = UserStatus.ACTIVE
    user.failed_login_count = 0
    user.locked_until = None
    write_audit(
        "admin.user_reactivated",
        entity_type="user",
        entity_id=user.id,
        entity_public_id=user.public_id,
        actor_user_id=actor.id,
        actor_role=PlatformRole.SUPER_ADMIN,
        before={"status": before},
        after={"status": user.status},
        reason=reason,
    )
    db.session.commit()
    return admin_user_payload(user)
