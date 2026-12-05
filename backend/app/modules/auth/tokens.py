"""Session tokens and cookies.

* Access token: short-lived JWT (HS256, algorithm pinned), cookie ``fc_access``.
  Claims: iss, sub (user public ID), sid (session family ID), typ, iat, exp.
  It carries **no roles or tenant IDs**: every request re-reads them from the database.
* Refresh token: opaque 256-bit value, cookie ``fc_refresh`` (path /api/v1/auth only),
  stored as SHA-256 in ``auth_sessions``. Rotated on every use.
* CSRF token: HMAC of the session family, cookie ``fc_csrf`` (readable by the SPA),
  sent back in the ``X-CSRF-Token`` header on unsafe requests (double submit + binding).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

import jwt
from flask import Response, current_app

from app.core.ids import new_ulid
from app.core.security import derive_key, generate_token, hash_token
from app.core.time import utcnow
from app.extensions import db
from app.modules.auth.models import AuthSession, PlatformRole, User

ACCESS_COOKIE = "fc_access"
REFRESH_COOKIE = "fc_refresh"
CSRF_COOKIE = "fc_csrf"
CSRF_HEADER = "X-CSRF-Token"
JWT_ISSUER = "fishconnect"
JWT_ALGORITHM = "HS256"
ACCESS_COOKIE_PATH = "/api"
REFRESH_COOKIE_PATH = "/api/v1/auth"


@dataclass(frozen=True)
class IssuedSession:
    family_id: str
    access_token: str
    refresh_token: str
    csrf_token: str
    refresh_expires_at: datetime


def encode_access_token(user: User, family_id: str) -> str:
    issued_at = int(time.time())
    claims = {
        "iss": JWT_ISSUER,
        "sub": user.public_id,
        "sid": family_id,
        "typ": "access",
        "iat": issued_at,
        "exp": issued_at + int(current_app.config["ACCESS_TOKEN_TTL_S"]),
    }
    return jwt.encode(claims, derive_key("jwt-access"), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str, *, verify_exp: bool = True) -> dict:
    """Raise ``jwt.InvalidTokenError`` (or ``ExpiredSignatureError``) if invalid."""
    claims = jwt.decode(
        token,
        derive_key("jwt-access"),
        algorithms=[JWT_ALGORITHM],
        issuer=JWT_ISSUER,
        options={"require": ["iss", "sub", "sid", "typ", "iat", "exp"], "verify_exp": verify_exp},
        leeway=5,
    )
    if claims.get("typ") != "access":
        raise jwt.InvalidTokenError("wrong token type")
    return claims


def csrf_token_for(family_id: str) -> str:
    digest = hmac.new(derive_key("csrf"), family_id.encode("ascii"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def csrf_matches(family_id: str, presented: str | None) -> bool:
    return bool(presented) and hmac.compare_digest(csrf_token_for(family_id), presented)


def session_ttl_s(user: User) -> int:
    cfg = current_app.config
    if user.platform_role == PlatformRole.SUPER_ADMIN:
        return int(cfg["ADMIN_SESSION_TTL_S"])
    return int(cfg["REFRESH_TOKEN_TTL_S"])


def start_session(user: User, *, user_agent: str | None, ip: bytes | None) -> IssuedSession:
    """Create a new session family (login). The caller commits."""
    family_id = new_ulid()
    expires_at = utcnow() + timedelta(seconds=session_ttl_s(user))
    return _issue(user, family_id, expires_at, user_agent=user_agent, ip=ip)


def continue_session(
    user: User, family_id: str, expires_at: datetime, *, user_agent: str | None, ip: bytes | None
) -> IssuedSession:
    """Issue the next refresh token of a family (rotation). The family keeps its absolute
    expiry, so refreshing never extends a session beyond its original lifetime."""
    return _issue(user, family_id, expires_at, user_agent=user_agent, ip=ip)


def _issue(user, family_id, expires_at, *, user_agent, ip) -> IssuedSession:
    refresh_token = generate_token()
    db.session.add(
        AuthSession(
            user_id=user.id,
            family_id=family_id,
            refresh_token_hash=hash_token(refresh_token),
            user_agent=(user_agent or "")[:255] or None,
            ip_address=ip,
            expires_at=expires_at,
        )
    )
    return IssuedSession(
        family_id=family_id,
        access_token=encode_access_token(user, family_id),
        refresh_token=refresh_token,
        csrf_token=csrf_token_for(family_id),
        refresh_expires_at=expires_at,
    )


def revoke_family(family_id: str, reason: str) -> int:
    now = utcnow()
    return (
        db.session.query(AuthSession)
        .filter(AuthSession.family_id == family_id, AuthSession.revoked_at.is_(None))
        .update({"revoked_at": now, "revoked_reason": reason}, synchronize_session=False)
    )


def revoke_user_sessions(user_id: int, reason: str, *, except_family: str | None = None) -> int:
    now = utcnow()
    query = db.session.query(AuthSession).filter(
        AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None)
    )
    if except_family:
        query = query.filter(AuthSession.family_id != except_family)
    return query.update({"revoked_at": now, "revoked_reason": reason}, synchronize_session=False)


def set_auth_cookies(response: Response, issued: IssuedSession) -> None:
    cfg = current_app.config
    secure = bool(cfg["AUTH_COOKIE_SECURE"])
    refresh_max_age = max(0, int((issued.refresh_expires_at - utcnow()).total_seconds()))
    response.set_cookie(
        ACCESS_COOKIE,
        issued.access_token,
        max_age=int(cfg["ACCESS_TOKEN_TTL_S"]),
        path=ACCESS_COOKIE_PATH,
        secure=secure,
        httponly=True,
        samesite="Lax",
    )
    response.set_cookie(
        REFRESH_COOKIE,
        issued.refresh_token,
        max_age=refresh_max_age,
        path=REFRESH_COOKIE_PATH,
        secure=secure,
        httponly=True,
        samesite="Lax",
    )
    response.set_cookie(
        CSRF_COOKIE,
        issued.csrf_token,
        max_age=refresh_max_age,
        path="/",
        secure=secure,
        httponly=False,  # the SPA reads it and echoes it in X-CSRF-Token
        samesite="Lax",
    )


def clear_auth_cookies(response: Response) -> None:
    secure = bool(current_app.config["AUTH_COOKIE_SECURE"])
    for name, path, httponly in (
        (ACCESS_COOKIE, ACCESS_COOKIE_PATH, True),
        (REFRESH_COOKIE, REFRESH_COOKIE_PATH, True),
        (CSRF_COOKIE, "/", False),
    ):
        response.delete_cookie(name, path=path, secure=secure, httponly=httponly, samesite="Lax")
