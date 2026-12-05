"""Registration: customers, stall owners, existing customers becoming owners."""

import pytest
from sqlalchemy import func, select

from app.extensions import db
from app.modules.auth.models import User
from app.modules.platform.models import AuditLog, OutboxMessage
from app.modules.tenancy.models import Tenant
from app.modules.tenancy.permissions import TENANT_PERMISSION_CODES
from tests.helpers import PASSWORD, code, customer_payload, owner_payload, user_by

pytestmark = pytest.mark.db

REGISTER_CUSTOMER = "/api/v1/auth/register/customer"
REGISTER_OWNER = "/api/v1/auth/register/owner"


def _count(app, model) -> int:
    with app.app_context():
        return db.session.execute(select(func.count()).select_from(model)).scalar_one()


def test_customer_registration_creates_account_and_session(api, db_app):
    response = api.post(REGISTER_CUSTOMER, customer_payload(phone="+91 98470 00001"))
    assert response.status_code == 201
    body = response.get_json()
    assert body["user"]["platform_role"] == "CUSTOMER"
    assert body["user"]["phone"] == "+919847000001"
    assert body["user"]["memberships"] == []
    assert body["csrf_token"] == api.csrf
    assert api.get("/api/v1/auth/me").status_code == 200

    user = user_by(db_app, phone_e164="+919847000001")
    assert user.password_hash.startswith("$argon2id$")
    assert PASSWORD not in user.password_hash
    assert user.terms_accepted_at is not None
    assert _count(db_app, OutboxMessage) == 0  # no email given, nothing to verify


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"phone": "12345"}, "phone"),
        ({"password": "password123"}, "password"),
        ({"password": "short"}, "password"),
        ({"password": "9847000001"}, "password"),  # same as the phone number
        ({"accept_terms": False}, "accept_terms"),
        ({"full_name": "A"}, "full_name"),
        ({"email": "not-an-email"}, "email"),
        ({"preferred_locale": "fr"}, "preferred_locale"),
    ],
)
def test_customer_registration_validation(api, db_app, overrides, field):
    response = api.post(REGISTER_CUSTOMER, customer_payload(**overrides))
    assert response.status_code == 400
    assert field in response.get_json()["error"]["details"]["fields"]
    assert _count(db_app, User) == 0


@pytest.mark.parametrize(
    "forged",
    [
        {"platform_role": "SUPER_ADMIN"},
        {"status": "ACTIVE"},
        {"tenant_id": "01JABCDEFGHJKMNPQRSTVWXYZ0"},
        {"role": "OWNER"},
        {"must_change_password": False},
        {"email_verified_at": "2026-01-01T00:00:00"},
    ],
)
def test_privileged_fields_from_client_are_rejected(api, db_app, forged):
    response = api.post(REGISTER_CUSTOMER, {**customer_payload(), **forged})
    assert response.status_code == 400
    assert code(response) == "VALIDATION_FAILED"
    assert _count(db_app, User) == 0


def test_duplicate_phone_or_email_is_rejected(api, make_api):
    assert api.post(REGISTER_CUSTOMER, customer_payload(email="a@example.com")).status_code == 201
    other = make_api()
    same_phone = other.post(REGISTER_CUSTOMER, customer_payload(email="b@example.com"))
    assert same_phone.status_code == 409 and code(same_phone) == "ACCOUNT_EXISTS"
    same_email = other.post(
        REGISTER_CUSTOMER, customer_payload(phone="9847000002", email="A@Example.COM")
    )
    assert same_email.status_code == 409 and code(same_email) == "ACCOUNT_EXISTS"


def test_owner_registration_creates_draft_tenant_and_owner_membership(api, db_app):
    response = api.post(REGISTER_OWNER, owner_payload())
    assert response.status_code == 201
    user = response.get_json()["user"]
    assert len(user["memberships"]) == 1
    membership = user["memberships"][0]
    assert membership["role"] == "OWNER"
    assert membership["tenant_status"] == "DRAFT"
    assert set(membership["permissions"]) == TENANT_PERMISSION_CODES
    assert user["email_verified"] is False

    with db_app.app_context():
        tenant = db.session.execute(select(Tenant)).scalar_one()
        assert tenant.legal_name == "Kollam Fresh Fish"
        email = db.session.execute(select(OutboxMessage)).scalar_one()
        assert email.template_code == "auth.verify_email"
        assert "#token=" in email.payload["verify_url"]  # fragment: never sent to servers
        actions = set(db.session.execute(select(AuditLog.action)).scalars())
        assert {"user.registered", "tenant.created"} <= actions


def test_owner_registration_requires_email_and_stall_name(api):
    payload = owner_payload()
    del payload["email"], payload["stall_name"]
    response = api.post(REGISTER_OWNER, payload)
    assert response.status_code == 400
    assert {"email", "stall_name"} <= set(response.get_json()["error"]["details"]["fields"])


def test_existing_customer_can_become_owner_once(api):
    assert api.post(REGISTER_CUSTOMER, customer_payload()).status_code == 201
    no_email = api.post(
        "/api/v1/auth/become-owner", {"stall_name": "Anitha Fish", "accept_terms": True}
    )
    assert no_email.status_code == 400
    response = api.post(
        "/api/v1/auth/become-owner",
        {"stall_name": "Anitha Fish", "email": "anitha@example.com", "accept_terms": True},
    )
    assert response.status_code == 201
    assert response.get_json()["user"]["memberships"][0]["role"] == "OWNER"
    assert api.get("/api/v1/stall/context").status_code == 200
    again = api.post(
        "/api/v1/auth/become-owner", {"stall_name": "Second Stall", "accept_terms": True}
    )
    assert again.status_code == 409 and code(again) == "TENANT_EXISTS"


def test_registration_requires_json(api):
    response = api.client.post(REGISTER_CUSTOMER, data="phone=1")
    assert response.status_code == 415
