"""Login, lockout, tokens, refresh rotation, logout, CSRF and rate limiting."""

import base64
import json
import time
from datetime import timedelta

import jwt
import pytest
from argon2 import PasswordHasher
from sqlalchemy import select

from app import create_app
from app.core import totp
from app.core.rate_limit import limiter
from app.core.security import derive_key
from app.core.time import utcnow
from app.extensions import db
from app.modules.auth.models import AuthSession
from app.modules.platform.models import AuditLog
from tests.helpers import (
    PASSWORD,
    Api,
    code,
    customer_payload,
    make_super_admin,
    update_user,
    user_by,
)
from tests.support import register_test_routes

pytestmark = pytest.mark.db

ME = "/api/v1/auth/me"


@pytest.fixture
def customer(api, make_api):
    """A registered customer with email; returns a fresh, logged-out client."""
    response = api.post(
        "/api/v1/auth/register/customer", customer_payload(email="anitha@example.com")
    )
    assert response.status_code == 201
    assert api.post("/api/v1/auth/logout").status_code == 204
    return make_api()


def _session_rows(app, client: Api) -> list[AuthSession]:
    """Rows of the session family the client's access token belongs to."""
    sid = jwt.decode(client.cookie("fc_access", path="/api"), options={"verify_signature": False})
    with app.app_context():
        rows = db.session.execute(
            select(AuthSession).where(AuthSession.family_id == sid["sid"]).order_by(AuthSession.id)
        ).scalars()
        return list(rows)


def _set_cookies(response) -> dict[str, str]:
    return {h.split("=", 1)[0]: h for h in response.headers.getlist("Set-Cookie")}


@pytest.mark.parametrize("identifier", ["9847000001", "+91 98470 00001", "Anitha@Example.com"])
def test_login_with_phone_or_email(customer, identifier):
    response = customer.login(identifier)
    assert response.status_code == 200
    assert response.get_json()["user"]["platform_role"] == "CUSTOMER"
    assert customer.get(ME).status_code == 200


def test_auth_cookies_are_httponly_samesite_and_scoped(customer):
    cookies = _set_cookies(customer.login("9847000001"))
    access, refresh, csrf = cookies["fc_access"], cookies["fc_refresh"], cookies["fc_csrf"]
    assert "HttpOnly" in access and "SameSite=Lax" in access and "Path=/api" in access
    assert "HttpOnly" in refresh and "Path=/api/v1/auth" in refresh
    assert "HttpOnly" not in csrf  # the SPA must read it
    assert "Secure" not in access  # testing; production sets Secure (see test_config)


def test_access_token_carries_no_roles_or_tenant(customer):
    customer.login("9847000001")
    token = customer.cookie("fc_access", path="/api")
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert set(claims) == {"iss", "sub", "sid", "typ", "iat", "exp"}


def test_wrong_password_and_unknown_user_look_identical(customer):
    wrong = customer.login("9847000001", "Wrong#Password1")
    unknown = customer.login("9847999999", "Wrong#Password1")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.get_json()["error"]["message"] == unknown.get_json()["error"]["message"]
    assert code(wrong) == code(unknown) == "INVALID_CREDENTIALS"
    assert customer.get(ME).status_code == 401


def test_account_locks_after_five_failures(customer, db_app):
    for _ in range(4):
        assert code(customer.login("9847000001", "Wrong#Password1")) == "INVALID_CREDENTIALS"
    locked = customer.login("9847000001", "Wrong#Password1")
    assert locked.status_code == 423 and code(locked) == "ACCOUNT_LOCKED"
    assert locked.get_json()["error"]["details"]["retry_after_s"] > 0
    # even the correct password is refused while locked
    assert code(customer.login("9847000001")) == "ACCOUNT_LOCKED"
    with db_app.app_context():
        actions = db.session.execute(select(AuditLog.action)).scalars().all()
        assert "auth.account_locked" in actions
    # lock expires
    user = user_by(db_app, phone_e164="+919847000001")
    update_user(db_app, user.public_id, locked_until=utcnow() - timedelta(seconds=1))
    assert customer.login("9847000001").status_code == 200
    assert user_by(db_app, phone_e164="+919847000001").failed_login_count == 0


def test_suspended_account_cannot_log_in_and_is_signed_out(customer, db_app):
    assert customer.login("9847000001").status_code == 200
    user = user_by(db_app, phone_e164="+919847000001")
    update_user(db_app, user.public_id, status="SUSPENDED")
    assert code(customer.get(ME)) == "SESSION_EXPIRED"  # effective on the next request
    assert code(customer.login("9847000001")) == "ACCOUNT_SUSPENDED"
    # without the right password, suspension is not revealed
    assert code(customer.login("9847000001", "Wrong#Password1")) == "INVALID_CREDENTIALS"


def test_tampered_and_expired_access_tokens_are_rejected(customer, db_app):
    customer.login("9847000001")
    token = customer.cookie("fc_access", path="/api")
    claims = jwt.decode(token, options={"verify_signature": False})
    with db_app.app_context():
        key = derive_key("jwt-access")
    other_key_token = jwt.encode(claims, "x" * 32, algorithm="HS256")
    expired = jwt.encode({**claims, "exp": int(time.time()) - 60}, key, algorithm="HS256")
    for forged, expected in ((other_key_token, "UNAUTHENTICATED"), (expired, "TOKEN_EXPIRED")):
        customer.client.set_cookie("fc_access", forged, path="/api")
        response = customer.get(ME)
        assert response.status_code == 401 and code(response) == expected


def test_refresh_rotates_tokens_and_keeps_absolute_expiry(customer, db_app):
    customer.login("9847000001")
    first_refresh = customer.cookie("fc_refresh", path="/api/v1/auth")
    response = customer.post("/api/v1/auth/refresh")
    assert response.status_code == 200
    assert customer.cookie("fc_refresh", path="/api/v1/auth") != first_refresh
    assert customer.get(ME).status_code == 200
    rows = _session_rows(db_app, customer)
    assert len(rows) == 2
    assert rows[0].revoked_reason == "ROTATED" and rows[1].revoked_at is None
    assert rows[0].expires_at == rows[1].expires_at


def test_refresh_token_reuse_revokes_the_whole_session(customer, db_app):
    customer.login("9847000001")
    stolen = customer.cookie("fc_refresh", path="/api/v1/auth")
    assert customer.post("/api/v1/auth/refresh").status_code == 200

    # within the grace window (two tabs refreshing at once): a soft conflict
    attacker = Api(db_app.test_client())
    attacker.client.set_cookie("fc_refresh", stolen, path="/api/v1/auth")
    csrf = customer.csrf
    soft = attacker.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert soft.status_code == 409 and code(soft) == "REFRESH_IN_PROGRESS"
    assert customer.get(ME).status_code == 200

    # after the grace window: treated as theft, the whole family is revoked
    db_app.config["REFRESH_REUSE_GRACE_S"] = 0
    reuse = attacker.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert reuse.status_code == 401
    assert code(customer.get(ME)) == "SESSION_EXPIRED"
    assert customer.post("/api/v1/auth/refresh").status_code == 401
    with db_app.app_context():
        actions = db.session.execute(select(AuditLog.action)).scalars().all()
        assert "auth.refresh_token_reuse" in actions


def test_refresh_requires_csrf_token_bound_to_the_session(customer, make_api):
    customer.login("9847000001")
    assert code(customer.post("/api/v1/auth/refresh", csrf=False)) == "CSRF_FAILED"
    other = make_api()
    other.post("/api/v1/auth/register/customer", customer_payload(phone="9847000009"))
    foreign_csrf = other.csrf
    response = customer.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": foreign_csrf})
    assert response.status_code == 403
    assert customer.post("/api/v1/auth/refresh").status_code == 200


def test_csrf_is_required_for_unsafe_authenticated_requests(customer):
    customer.login("9847000001")
    assert customer.get(ME).status_code == 200  # safe methods need no token
    no_header = customer.post("/api/v1/auth/logout-all", csrf=False)
    assert no_header.status_code == 403 and code(no_header) == "CSRF_FAILED"
    # attacker who can plant cookies sets header == cookie to a value of their choice
    customer.client.set_cookie("fc_csrf", "attacker-chosen", path="/")
    planted = customer.post("/api/v1/auth/logout-all", headers={"X-CSRF-Token": "attacker-chosen"})
    assert planted.status_code == 403 and code(planted) == "CSRF_FAILED"


def test_logout_revokes_session_and_clears_cookies(customer, db_app):
    customer.login("9847000001")
    old_access = customer.cookie("fc_access", path="/api")
    response = customer.post("/api/v1/auth/logout")
    assert response.status_code == 204
    cleared = _set_cookies(response)
    assert all(name in cleared for name in ("fc_access", "fc_refresh", "fc_csrf"))
    assert customer.get(ME).status_code == 401
    # a copied access token stops working immediately, not after it expires
    customer.client.set_cookie("fc_access", old_access, path="/api")
    assert code(customer.get(ME)) == "SESSION_EXPIRED"
    with db_app.app_context():
        assert all(
            s.revoked_at is not None for s in db.session.execute(select(AuthSession)).scalars()
        )


def test_logout_without_session_is_harmless(api):
    assert api.post("/api/v1/auth/logout").status_code == 204


def test_logout_all_signs_out_every_device(customer, make_api):
    phone = make_api()
    assert customer.login("9847000001").status_code == 200
    assert phone.login("9847000001").status_code == 200
    assert customer.post("/api/v1/auth/logout-all").status_code == 204
    assert phone.get(ME).status_code == 401
    assert phone.post("/api/v1/auth/refresh").status_code == 401


def test_password_is_rehashed_when_cost_parameters_change(customer, db_app):
    user = user_by(db_app, phone_e164="+919847000001")
    weak = PasswordHasher(time_cost=1, memory_cost=16, parallelism=2).hash(PASSWORD)
    update_user(db_app, user.public_id, password_hash=weak)
    assert customer.login("9847000001").status_code == 200
    assert user_by(db_app, phone_e164="+919847000001").password_hash != weak


def test_super_admin_requires_totp_and_rejects_replay(api, db_app):
    secret = make_super_admin(db_app)
    email = "ops@fishconnect.example"
    assert code(api.login(email)) == "TOTP_REQUIRED"
    assert code(api.login(email, totp_code="000000")) in {"TOTP_INVALID"}
    current = totp.totp(secret)
    assert api.login(email, totp_code=current).status_code == 200
    replay = Api(db_app.test_client()).login(email, totp_code=current)
    assert code(replay) == "TOTP_INVALID"
    with db_app.app_context():
        session = db.session.execute(select(AuthSession)).scalar_one()
        lifetime = session.expires_at - session.created_at
        assert timedelta(hours=7) < lifetime <= timedelta(hours=8, seconds=5)


def test_login_rate_limit(migrated_db, monkeypatch):
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    app = create_app("testing", overrides={"RATELIMIT_ENABLED": True})
    register_test_routes(app)
    limiter.reset()
    client = Api(app.test_client())
    statuses = [client.login("9847055555", "Wrong#Password1").status_code for _ in range(11)]
    assert statuses[:10] == [401] * 10
    assert statuses[10] == 429
    response = client.login("9847055555", "Wrong#Password1")
    assert code(response) == "RATE_LIMITED"
    assert "Retry-After" in response.headers
    limiter.reset()
