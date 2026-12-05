"""Authentication middleware and authorization decorators.

Rules (see README "Authentication and authorization"):
* Identity comes only from the signed access cookie, then the user and session are
  re-loaded from the database on every request. Suspension, deactivation, logout and
  password changes therefore take effect on the next request.
* Roles and tenant access are never read from the client: no role claims in tokens,
  and request bodies that try to send them are rejected by the schemas.
* Unsafe requests that carry auth cookies need a valid CSRF token.
"""

from __future__ import annotations

import hmac
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any

import jwt
from flask import Flask, current_app, g, request
from sqlalchemy import select

from app.core.errors import Forbidden, Unauthenticated
from app.core.time import utcnow
from app.extensions import db
from app.modules.auth.errors import CsrfFailed, PasswordChangeRequired, SessionExpired, TokenExpired
from app.modules.auth.models import AuthSession, PlatformRole, User
from app.modules.auth.tokens import (
    ACCESS_COOKIE,
    CSRF_COOKIE,
    CSRF_HEADER,
    REFRESH_COOKIE,
    csrf_matches,
    decode_access_token,
)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass(frozen=True)
class Identity:
    user: User
    family_id: str


def csrf_exempt(view: Callable) -> Callable:
    """For endpoints that don't rely on cookie authentication (login, register, reset)."""
    view._csrf_exempt = True  # type: ignore[attr-defined]
    return view


def _is_csrf_exempt() -> bool:
    view = current_app.view_functions.get(request.endpoint or "")
    return view is None or getattr(view, "_csrf_exempt", False)


def is_unsafe_request() -> bool:
    return request.method not in SAFE_METHODS


def init_auth(app: Flask) -> None:
    @app.before_request
    def csrf_double_submit_check() -> None:
        """First CSRF layer: header must equal cookie whenever auth cookies are present.
        The second layer (token bound to the session family) runs when the session loads."""
        if not is_unsafe_request() or _is_csrf_exempt():
            return
        if not (request.cookies.get(ACCESS_COOKIE) or request.cookies.get(REFRESH_COOKIE)):
            return
        header = request.headers.get(CSRF_HEADER, "")
        cookie = request.cookies.get(CSRF_COOKIE, "")
        if not header or not cookie or not hmac.compare_digest(header, cookie):
            raise CsrfFailed()


def _resolve_identity() -> Identity:
    token = request.cookies.get(ACCESS_COOKIE)
    if not token:
        raise Unauthenticated()
    try:
        claims = decode_access_token(token)
    except jwt.ExpiredSignatureError as exc:
        raise TokenExpired() from exc
    except jwt.InvalidTokenError as exc:
        raise Unauthenticated() from exc

    user = db.session.execute(
        select(User).where(User.public_id == claims["sub"])
    ).scalar_one_or_none()
    if user is None or not user.is_active:
        raise SessionExpired()
    family_id = claims["sid"]
    active = db.session.execute(
        select(AuthSession.id)
        .where(
            AuthSession.family_id == family_id,
            AuthSession.user_id == user.id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > utcnow(),
        )
        .limit(1)
    ).first()
    if active is None:
        raise SessionExpired()
    if (
        is_unsafe_request()
        and not _is_csrf_exempt()
        and not csrf_matches(family_id, request.headers.get(CSRF_HEADER))
    ):
        raise CsrfFailed()
    return Identity(user=user, family_id=family_id)


def current_identity() -> Identity:
    """The authenticated identity for this request (raises 401 if not authenticated)."""
    if "identity" not in g:
        g.identity = _resolve_identity()
    return g.identity


def current_user() -> User:
    return current_identity().user


def login_required(view: Callable | None = None, *, allow_pending_password_change=False):
    """Require a valid session. Users with a temporary password may only reach endpoints
    marked ``allow_pending_password_change`` (me, change password, logout)."""

    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any):
            identity = current_identity()
            if identity.user.must_change_password and not allow_pending_password_change:
                raise PasswordChangeRequired()
            return fn(*args, **kwargs)

        return wrapper

    return decorator(view) if view is not None else decorator


def require_platform_role(*roles: str) -> Callable:
    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        @login_required
        def wrapper(*args: Any, **kwargs: Any):
            if current_user().platform_role not in roles:
                raise Forbidden()
            return fn(*args, **kwargs)

        return wrapper

    return decorator


customer_required = require_platform_role(PlatformRole.CUSTOMER)
super_admin_required = require_platform_role(PlatformRole.SUPER_ADMIN)
