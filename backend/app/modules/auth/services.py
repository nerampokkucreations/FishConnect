"""Account and session services: registration, login, refresh, logout, passwords, email
verification. Every function commits its own transaction (one use case = one commit)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

import jwt
from flask import current_app, request
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.core import totp
from app.core.errors import Forbidden, ValidationFailed
from app.core.security import (
    PasswordPolicyError,
    check_password_policy,
    dummy_verify,
    generate_token,
    hash_password,
    hash_token,
    password_needs_rehash,
    verify_password,
)
from app.core.time import utcnow
from app.extensions import db
from app.modules.auth.errors import (
    AccountDeactivated,
    AccountExists,
    AccountLocked,
    AccountSuspended,
    CsrfFailed,
    InvalidCredentials,
    InvalidCurrentPassword,
    RefreshInProgress,
    SessionExpired,
    TokenInvalid,
    TotpInvalid,
    TotpRequired,
)
from app.modules.auth.models import (
    AuthSession,
    AuthToken,
    PlatformRole,
    TokenPurpose,
    User,
    UserStatus,
)
from app.modules.auth.schemas import normalize_phone
from app.modules.auth.tokens import (
    IssuedSession,
    continue_session,
    csrf_matches,
    decode_access_token,
    revoke_family,
    revoke_user_sessions,
    start_session,
)
from app.modules.platform.audit import packed_ip, write_audit
from app.modules.platform.outbox import enqueue_email
from app.modules.tenancy.access import has_active_membership
from app.modules.tenancy.services import create_owned_tenant

TERMS_VERSION = "2026-12"
MAX_RESET_REQUESTS_PER_HOUR = 3


@dataclass(frozen=True)
class ClientInfo:
    user_agent: str | None
    ip: bytes | None

    @classmethod
    def from_request(cls) -> ClientInfo:
        return cls(user_agent=request.headers.get("User-Agent"), ip=packed_ip(request.remote_addr))


# ---------------------------------------------------------------- helpers


def enforce_password_policy(password: str, *, personal=(), field: str = "password") -> None:
    try:
        check_password_policy(password, personal=tuple(personal))
    except PasswordPolicyError as exc:
        raise ValidationFailed(details={"fields": {field: [str(exc)]}}) from exc


def _ensure_available(phone: str | None, email: str | None) -> None:
    conditions = []
    if phone:
        conditions.append(User.phone_e164 == phone)
    if email:
        conditions.append(User.email == email)
    if conditions and db.session.execute(select(User.id).where(or_(*conditions))).first():
        raise AccountExists()


def _flush_new_account() -> None:
    try:
        db.session.flush()
    except IntegrityError as exc:  # concurrent registration with the same phone/email
        db.session.rollback()
        raise AccountExists() from exc


def find_user_for_login(identifier: str) -> User | None:
    """Identifier may be an email, an Indian mobile number or an employee username."""
    value = identifier.strip()
    if "@" in value:
        condition = User.email == value.lower()
    elif (phone := normalize_phone(value)) is not None:
        condition = User.phone_e164 == phone
    else:
        condition = User.username == value.lower()
    # Row lock: concurrent attempts update the failure counter one at a time.
    return db.session.execute(select(User).where(condition).with_for_update()).scalar_one_or_none()


def _issue_single_use_token(user: User, purpose: str, ttl_s: int) -> str:
    now = utcnow()
    # Only the newest link works: earlier unused tokens of the same purpose are retired.
    db.session.query(AuthToken).filter(
        AuthToken.user_id == user.id, AuthToken.purpose == purpose, AuthToken.used_at.is_(None)
    ).update({"used_at": now}, synchronize_session=False)
    raw = generate_token()
    db.session.add(
        AuthToken(
            user_id=user.id,
            purpose=purpose,
            token_hash=hash_token(raw),
            expires_at=now + timedelta(seconds=ttl_s),
        )
    )
    return raw


def _consume_single_use_token(raw: str, purpose: str) -> tuple[AuthToken, User]:
    row = db.session.execute(
        select(AuthToken)
        .where(AuthToken.purpose == purpose, AuthToken.token_hash == hash_token(raw))
        .with_for_update()
    ).scalar_one_or_none()
    if row is None or row.used_at is not None or row.expires_at <= utcnow():
        db.session.rollback()
        raise TokenInvalid()
    user = db.session.get(User, row.user_id)
    if user is None or not user.is_active:
        db.session.rollback()
        raise TokenInvalid()
    row.used_at = utcnow()
    return row, user


def send_email_verification(user: User) -> None:
    if not user.email:
        return
    raw = _issue_single_use_token(
        user, TokenPurpose.EMAIL_VERIFY, current_app.config["EMAIL_VERIFY_TTL_S"]
    )
    base = current_app.config["FRONTEND_BASE_URL"].rstrip("/")
    enqueue_email(
        recipient=user.email,
        template_code="auth.verify_email",
        locale=user.preferred_locale,
        # The token is in the URL fragment, so it never reaches server logs or Referer headers.
        payload={"name": user.full_name, "verify_url": f"{base}/verify-email#token={raw}"},
        dedupe_key=f"verify:{hash_token(raw)[:40]}",
    )


# ---------------------------------------------------------------- registration


def _new_user(data: dict, *, platform_role: str) -> User:
    now = utcnow()
    user = User(
        phone_e164=data["phone"],
        email=data.get("email"),
        password_hash=hash_password(data["password"]),
        full_name=data["full_name"],
        preferred_locale=data["preferred_locale"],
        platform_role=platform_role,
        status=UserStatus.ACTIVE,
        terms_version=TERMS_VERSION,
        terms_accepted_at=now,
    )
    db.session.add(user)
    _flush_new_account()
    return user


def register_customer(data: dict, client: ClientInfo) -> tuple[User, IssuedSession]:
    enforce_password_policy(data["password"], personal=(data["phone"], data.get("email")))
    _ensure_available(data["phone"], data.get("email"))
    user = _new_user(data, platform_role=PlatformRole.CUSTOMER)
    send_email_verification(user)
    write_audit(
        "user.registered",
        entity_type="user",
        entity_id=user.id,
        entity_public_id=user.public_id,
        actor_user_id=user.id,
        actor_role="CUSTOMER",
        after={"platform_role": user.platform_role},
    )
    issued = start_session(user, user_agent=client.user_agent, ip=client.ip)
    db.session.commit()
    return user, issued


def register_owner(data: dict, client: ClientInfo) -> tuple[User, IssuedSession]:
    """Owner self-registration: user + DRAFT tenant + OWNER membership (BR-M01-1/2). The
    tenant stays non-public until a super admin approves it."""
    enforce_password_policy(data["password"], personal=(data["phone"], data["email"]))
    _ensure_available(data["phone"], data["email"])
    # Owners can also shop on the marketplace with the same account (BR-M01-1).
    user = _new_user(data, platform_role=PlatformRole.CUSTOMER)
    create_owned_tenant(user, data["stall_name"])
    send_email_verification(user)
    write_audit(
        "user.registered",
        entity_type="user",
        entity_id=user.id,
        entity_public_id=user.public_id,
        actor_user_id=user.id,
        actor_role="OWNER",
        after={"platform_role": user.platform_role, "owner": True},
    )
    issued = start_session(user, user_agent=client.user_agent, ip=client.ip)
    db.session.commit()
    return user, issued


def become_owner(user: User, data: dict) -> None:
    """An existing customer registers a stall with the same account (BR-M01-1)."""
    if user.platform_role != PlatformRole.CUSTOMER:
        raise Forbidden()
    email = data.get("email")
    if not user.email:
        if not email:
            raise ValidationFailed(
                details={"fields": {"email": ["An email address is required for stall owners."]}}
            )
        _ensure_available(None, email)
        user.email = email
        user.email_verified_at = None
    create_owned_tenant(user, data["stall_name"])
    user.terms_version, user.terms_accepted_at = TERMS_VERSION, utcnow()
    if email and user.email == email:
        send_email_verification(user)
    db.session.commit()


# ---------------------------------------------------------------- login / sessions


def _record_failed_attempt(user: User) -> bool:
    """Count a failure; lock the account after LOGIN_MAX_FAILURES. Returns True if locked."""
    cfg = current_app.config
    user.failed_login_count = (user.failed_login_count or 0) + 1
    if user.failed_login_count >= cfg["LOGIN_MAX_FAILURES"]:
        user.failed_login_count = 0
        user.locked_until = utcnow() + timedelta(minutes=cfg["LOGIN_LOCK_MINUTES"])
        write_audit(
            "auth.account_locked",
            entity_type="user",
            entity_id=user.id,
            entity_public_id=user.public_id,
        )
        db.session.commit()
        return True
    db.session.commit()
    return False


def _locked_error(user: User) -> AccountLocked:
    retry_after = max(1, int((user.locked_until - utcnow()).total_seconds()))
    return AccountLocked(details={"retry_after_s": retry_after})


def login(
    identifier: str, password: str, totp_code: str | None, client: ClientInfo
) -> tuple[User, IssuedSession]:
    user = find_user_for_login(identifier)
    if user is None or user.status == UserStatus.DELETED:
        dummy_verify(password)
        db.session.rollback()
        raise InvalidCredentials()
    if user.locked_until and user.locked_until > utcnow():
        error = _locked_error(user)
        db.session.rollback()
        raise error
    if not verify_password(user.password_hash, password):
        if _record_failed_attempt(user):
            raise _locked_error(user)
        raise InvalidCredentials()
    # Status is revealed only after a correct password.
    if user.status == UserStatus.SUSPENDED:
        db.session.rollback()
        raise AccountSuspended()

    if user.platform_role == PlatformRole.SUPER_ADMIN:
        if not totp_code:
            db.session.rollback()
            raise TotpRequired()
        secret = totp.decrypt_secret(user.totp_secret_enc) if user.totp_secret_enc else None
        step = totp.verify(secret, totp_code, last_step=user.totp_last_step) if secret else None
        if step is None:
            if _record_failed_attempt(user):
                raise _locked_error(user)
            raise TotpInvalid()
        user.totp_last_step = step

    if user.platform_role == PlatformRole.NONE and not has_active_membership(user.id):
        db.session.rollback()
        raise AccountDeactivated()

    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = utcnow()
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    issued = start_session(user, user_agent=client.user_agent, ip=client.ip)
    write_audit(
        "auth.login",
        entity_type="user",
        entity_id=user.id,
        entity_public_id=user.public_id,
        actor_user_id=user.id,
        actor_role=user.platform_role,
    )
    db.session.commit()
    return user, issued


def refresh(refresh_token: str | None, csrf_header: str | None, client: ClientInfo):
    """Rotate the refresh token. Re-use of an already rotated token (outside a short grace
    window for concurrent tabs) is treated as theft: the whole session family is revoked."""
    if not refresh_token:
        raise SessionExpired()
    now = utcnow()
    row = db.session.execute(
        select(AuthSession)
        .where(AuthSession.refresh_token_hash == hash_token(refresh_token))
        .with_for_update()
    ).scalar_one_or_none()
    if row is None:
        db.session.rollback()
        raise SessionExpired()
    if not csrf_matches(row.family_id, csrf_header):
        db.session.rollback()
        raise CsrfFailed()
    if row.revoked_at is not None:
        grace = current_app.config["REFRESH_REUSE_GRACE_S"]
        if row.revoked_reason == "ROTATED":
            if (now - row.revoked_at).total_seconds() <= grace:
                db.session.rollback()
                raise RefreshInProgress()
            revoke_family(row.family_id, "REUSE_DETECTED")
            write_audit(
                "auth.refresh_token_reuse",
                entity_type="user",
                entity_id=row.user_id,
                actor_user_id=row.user_id,
                actor_role="UNKNOWN",
                after={"family_id": row.family_id},
            )
            db.session.commit()
        else:
            db.session.rollback()
        raise SessionExpired()
    if row.expires_at <= now:
        db.session.rollback()
        raise SessionExpired()
    user = db.session.get(User, row.user_id)
    if user is None or not user.is_active:
        revoke_family(row.family_id, "ACCOUNT_INACTIVE")
        db.session.commit()
        raise SessionExpired()

    row.revoked_at = now
    row.revoked_reason = "ROTATED"
    row.last_used_at = now
    issued = continue_session(
        user, row.family_id, row.expires_at, user_agent=client.user_agent, ip=client.ip
    )
    db.session.commit()
    return user, issued


def logout(refresh_token: str | None, access_token: str | None, csrf_header: str | None):
    """Revoke the current session family. Works with an expired access token."""
    family_id = None
    if refresh_token:
        family_id = db.session.execute(
            select(AuthSession.family_id).where(
                AuthSession.refresh_token_hash == hash_token(refresh_token)
            )
        ).scalar_one_or_none()
    if family_id is None and access_token:
        try:
            family_id = decode_access_token(access_token, verify_exp=False)["sid"]
        except jwt.InvalidTokenError:
            family_id = None
    if family_id is None:
        return
    if not csrf_matches(family_id, csrf_header):
        raise CsrfFailed()
    revoke_family(family_id, "LOGOUT")
    db.session.commit()


def logout_all(user: User) -> int:
    count = revoke_user_sessions(user.id, "LOGOUT_ALL")
    write_audit(
        "auth.logout_all",
        entity_type="user",
        entity_id=user.id,
        entity_public_id=user.public_id,
        actor_user_id=user.id,
        actor_role=user.platform_role,
    )
    db.session.commit()
    return count


# ---------------------------------------------------------------- passwords


def request_password_reset(email: str) -> None:
    """Always succeeds from the caller's view (no account enumeration). Email only: phone
    OTP reset arrives with SMS (R2); employees are reset by their owner."""
    user = db.session.execute(
        select(User).where(User.email == email, User.status == UserStatus.ACTIVE)
    ).scalar_one_or_none()
    if user is None:
        return
    recent = db.session.execute(
        select(func.count(AuthToken.id)).where(
            AuthToken.user_id == user.id,
            AuthToken.purpose == TokenPurpose.PASSWORD_RESET,
            AuthToken.created_at > utcnow() - timedelta(hours=1),
        )
    ).scalar_one()
    if recent >= MAX_RESET_REQUESTS_PER_HOUR:
        return
    raw = _issue_single_use_token(
        user, TokenPurpose.PASSWORD_RESET, current_app.config["PASSWORD_RESET_TTL_S"]
    )
    base = current_app.config["FRONTEND_BASE_URL"].rstrip("/")
    enqueue_email(
        recipient=user.email,
        template_code="auth.password_reset",
        locale=user.preferred_locale,
        payload={
            "name": user.full_name,
            "reset_url": f"{base}/reset-password#token={raw}",
            "expires_minutes": current_app.config["PASSWORD_RESET_TTL_S"] // 60,
        },
        dedupe_key=f"pwreset:{hash_token(raw)[:40]}",
    )
    write_audit(
        "auth.password_reset_requested",
        entity_type="user",
        entity_id=user.id,
        entity_public_id=user.public_id,
    )
    db.session.commit()


def reset_password(raw_token: str, new_password: str) -> None:
    _, user = _consume_single_use_token(raw_token, TokenPurpose.PASSWORD_RESET)
    try:
        enforce_password_policy(
            new_password,
            personal=(user.phone_e164, user.email, user.username),
            field="new_password",
        )
    except ValidationFailed:
        db.session.rollback()  # keep the token usable for a second attempt
        raise
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    user.failed_login_count = 0
    user.locked_until = None
    revoke_user_sessions(user.id, "PASSWORD_RESET")
    write_audit(
        "auth.password_reset",
        entity_type="user",
        entity_id=user.id,
        entity_public_id=user.public_id,
        actor_user_id=user.id,
        actor_role=user.platform_role,
    )
    db.session.commit()


def change_password(user: User, family_id: str, current: str, new: str) -> None:
    """Keeps the current session; signs out every other device."""
    if not verify_password(user.password_hash, current):
        raise InvalidCurrentPassword()
    if current == new:
        raise ValidationFailed(
            details={"fields": {"new_password": ["Choose a password you haven't used here."]}}
        )
    enforce_password_policy(
        new, personal=(user.phone_e164, user.email, user.username), field="new_password"
    )
    user.password_hash = hash_password(new)
    user.must_change_password = False
    revoke_user_sessions(user.id, "PASSWORD_CHANGED", except_family=family_id)
    write_audit(
        "auth.password_changed",
        entity_type="user",
        entity_id=user.id,
        entity_public_id=user.public_id,
        actor_user_id=user.id,
        actor_role=user.platform_role,
    )
    db.session.commit()


# ---------------------------------------------------------------- email verification


def verify_email(raw_token: str) -> None:
    _, user = _consume_single_use_token(raw_token, TokenPurpose.EMAIL_VERIFY)
    user.email_verified_at = utcnow()
    db.session.commit()


def resend_email_verification(user: User) -> None:
    if user.email and user.email_verified_at is None:
        send_email_verification(user)
        db.session.commit()
