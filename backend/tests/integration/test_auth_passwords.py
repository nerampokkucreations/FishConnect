"""Password reset, password change and email verification."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.security import hash_token
from app.core.time import utcnow
from app.extensions import db
from app.modules.auth.models import AuthToken
from app.modules.platform.models import OutboxMessage
from tests.helpers import (
    PASSWORD,
    code,
    customer_payload,
    last_email_token,
    owner_payload,
    update_user,
    user_by,
)

pytestmark = pytest.mark.db

FORGOT = "/api/v1/auth/password/forgot"
RESET = "/api/v1/auth/password/reset"
CHANGE = "/api/v1/auth/password/change"
NEW_PASSWORD = "Mathi&Chala77"


@pytest.fixture
def account(api):
    """Customer with an email address, logged in on ``api``."""
    response = api.post(
        "/api/v1/auth/register/customer", customer_payload(email="anitha@example.com")
    )
    assert response.status_code == 201
    return api


def _reset_emails(app) -> int:
    with app.app_context():
        return db.session.execute(
            select(func.count(OutboxMessage.id)).where(
                OutboxMessage.template_code == "auth.password_reset"
            )
        ).scalar_one()


def test_forgot_password_does_not_reveal_accounts(make_api, account, db_app):
    anonymous = make_api()
    unknown = anonymous.post(FORGOT, {"email": "nobody@example.com"})
    known = anonymous.post(FORGOT, {"email": "Anitha@Example.com"})
    assert unknown.status_code == known.status_code == 202
    assert unknown.get_json() == known.get_json()
    assert _reset_emails(db_app) == 1


def test_reset_token_is_stored_hashed_and_sent_in_url_fragment(make_api, account, db_app):
    make_api().post(FORGOT, {"email": "anitha@example.com"})
    raw = last_email_token(db_app, "auth.password_reset")
    with db_app.app_context():
        stored = db.session.execute(select(AuthToken.token_hash)).scalars().all()
    assert raw not in stored and hash_token(raw) in stored


def test_password_reset_flow_revokes_sessions(make_api, account, db_app):
    anonymous = make_api()
    anonymous.post(FORGOT, {"email": "anitha@example.com"})
    raw = last_email_token(db_app, "auth.password_reset")

    weak = anonymous.post(RESET, {"token": raw, "new_password": "password123"})
    assert weak.status_code == 400  # the token stays usable after a validation error
    assert anonymous.post(RESET, {"token": raw, "new_password": NEW_PASSWORD}).status_code == 204

    assert code(account.get("/api/v1/auth/me")) == "SESSION_EXPIRED"
    assert code(anonymous.login("9847000001", PASSWORD)) == "INVALID_CREDENTIALS"
    assert anonymous.login("9847000001", NEW_PASSWORD).status_code == 200
    reused = make_api().post(RESET, {"token": raw, "new_password": "Another#Pass99"})
    assert reused.status_code == 400 and code(reused) == "TOKEN_INVALID"


def test_reset_token_expires_and_newer_request_replaces_older(make_api, account, db_app):
    anonymous = make_api()
    anonymous.post(FORGOT, {"email": "anitha@example.com"})
    first = last_email_token(db_app, "auth.password_reset")
    anonymous.post(FORGOT, {"email": "anitha@example.com"})
    second = last_email_token(db_app, "auth.password_reset")
    assert code(anonymous.post(RESET, {"token": first, "new_password": NEW_PASSWORD})) == (
        "TOKEN_INVALID"
    )
    with db_app.app_context():
        db.session.query(AuthToken).filter_by(token_hash=hash_token(second)).update(
            {"expires_at": utcnow() - timedelta(seconds=1)}
        )
        db.session.commit()
    assert code(anonymous.post(RESET, {"token": second, "new_password": NEW_PASSWORD})) == (
        "TOKEN_INVALID"
    )
    garbage = anonymous.post(RESET, {"token": "x" * 43, "new_password": NEW_PASSWORD})
    assert code(garbage) == "TOKEN_INVALID"


def test_reset_requests_are_capped_per_account(make_api, account, db_app):
    anonymous = make_api()
    for _ in range(5):
        assert anonymous.post(FORGOT, {"email": "anitha@example.com"}).status_code == 202
    assert _reset_emails(db_app) == 3


def test_reset_unlocks_a_locked_account(make_api, account, db_app):
    user = user_by(db_app, email="anitha@example.com")
    update_user(db_app, user.public_id, locked_until=utcnow() + timedelta(minutes=15))
    anonymous = make_api()
    anonymous.post(FORGOT, {"email": "anitha@example.com"})
    raw = last_email_token(db_app, "auth.password_reset")
    anonymous.post(RESET, {"token": raw, "new_password": NEW_PASSWORD})
    assert anonymous.login("anitha@example.com", NEW_PASSWORD).status_code == 200


def test_suspended_user_cannot_use_reset_token(make_api, account, db_app):
    anonymous = make_api()
    anonymous.post(FORGOT, {"email": "anitha@example.com"})
    raw = last_email_token(db_app, "auth.password_reset")
    update_user(db_app, user_by(db_app, email="anitha@example.com").public_id, status="SUSPENDED")
    assert code(anonymous.post(RESET, {"token": raw, "new_password": NEW_PASSWORD})) == (
        "TOKEN_INVALID"
    )


def test_change_password_keeps_current_session_only(make_api, account):
    other_device = make_api()
    assert other_device.login("9847000001").status_code == 200

    wrong = account.post(CHANGE, {"current_password": "Nope#12345", "new_password": NEW_PASSWORD})
    assert wrong.status_code == 400 and code(wrong) == "INVALID_CURRENT_PASSWORD"
    same = account.post(CHANGE, {"current_password": PASSWORD, "new_password": PASSWORD})
    assert same.status_code == 400
    ok = account.post(CHANGE, {"current_password": PASSWORD, "new_password": NEW_PASSWORD})
    assert ok.status_code == 200

    assert account.get("/api/v1/auth/me").status_code == 200
    assert other_device.get("/api/v1/auth/me").status_code == 401
    assert make_api().login("9847000001", NEW_PASSWORD).status_code == 200


def test_change_password_requires_login(api):
    response = api.post(CHANGE, {"current_password": PASSWORD, "new_password": NEW_PASSWORD})
    assert response.status_code == 401


def test_email_verification(api, make_api, db_app):
    assert api.post("/api/v1/auth/register/owner", owner_payload()).status_code == 201
    raw = last_email_token(db_app, "auth.verify_email")
    assert make_api().post("/api/v1/auth/email/verify", {"token": raw}).status_code == 204
    assert api.get("/api/v1/auth/me").get_json()["user"]["email_verified"] is True
    reused = make_api().post("/api/v1/auth/email/verify", {"token": raw})
    assert code(reused) == "TOKEN_INVALID"


def test_resend_verification_requires_login(api, make_api, db_app):
    assert make_api().post("/api/v1/auth/email/resend").status_code == 401
    assert api.post("/api/v1/auth/register/owner", owner_payload()).status_code == 201
    first = last_email_token(db_app, "auth.verify_email")
    assert api.post("/api/v1/auth/email/resend").status_code == 202
    second = last_email_token(db_app, "auth.verify_email")
    assert first != second
    assert code(make_api().post("/api/v1/auth/email/verify", {"token": first})) == "TOKEN_INVALID"
