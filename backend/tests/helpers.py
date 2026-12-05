"""Test helpers: a CSRF-aware API client and data factories."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select

from app.core import totp
from app.core.security import hash_password
from app.extensions import db
from app.modules.auth.models import PlatformRole, User, UserStatus
from app.modules.platform.models import OutboxMessage

PASSWORD = "Karimeen#2026"
SAFE = {"GET", "HEAD", "OPTIONS"}


class Api:
    def __init__(self, client) -> None:
        self.client = client

    def cookie(self, name: str, path: str = "/") -> str | None:
        for candidate in (path, "/", "/api", "/api/v1/auth"):
            found = self.client.get_cookie(name, path=candidate)
            if found is not None:
                return found.value
        return None

    @property
    def csrf(self) -> str | None:
        return self.cookie("fc_csrf")

    def request(self, method: str, url: str, json: Any = None, *, headers=None, csrf=True):
        headers = dict(headers or {})
        if method.upper() not in SAFE and csrf and self.csrf and "X-CSRF-Token" not in headers:
            headers["X-CSRF-Token"] = self.csrf
        return self.client.open(url, method=method, json=json, headers=headers)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, json=None, **kw):
        return self.request("POST", url, json=json, **kw)

    def put(self, url, json=None, **kw):
        return self.request("PUT", url, json=json, **kw)

    def login(self, identifier: str, password: str = PASSWORD, **extra):
        return self.post(
            "/api/v1/auth/login", {"identifier": identifier, "password": password, **extra}
        )


def code(response) -> str | None:
    body = response.get_json(silent=True) or {}
    return (body.get("error") or {}).get("code")


def customer_payload(phone="9847000001", email=None, **overrides) -> dict:
    data = {
        "full_name": "Anitha Customer",
        "phone": phone,
        "password": PASSWORD,
        "preferred_locale": "ml",
        "accept_terms": True,
    }
    if email:
        data["email"] = email
    data.update(overrides)
    return data


def owner_payload(phone="9847100001", email="owner1@example.com", stall="Kollam Fresh Fish"):
    return {
        "full_name": "Rajan Owner",
        "phone": phone,
        "email": email,
        "password": PASSWORD,
        "preferred_locale": "en",
        "stall_name": stall,
        "accept_terms": True,
    }


def register_owner(api: Api, n: int = 1):
    """Register owner #n via the API; returns (api, user_json)."""
    response = api.post(
        "/api/v1/auth/register/owner",
        owner_payload(phone=f"98471000{n:02d}", email=f"owner{n}@example.com", stall=f"Stall {n}"),
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["user"]


def create_employee(owner_api: Api, permissions: list[str], name="Suresh Kumar"):
    response = owner_api.post(
        "/api/v1/stall/employees", {"full_name": name, "permissions": permissions}
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def employee_session(make_api, owner_api: Api, permissions: list[str], new_password=None):
    """Create an employee, log in with the temporary password and set a new one."""
    created = create_employee(owner_api, permissions)
    emp_api = make_api()
    username = created["employee"]["username"]
    assert emp_api.login(username, created["temporary_password"]).status_code == 200
    response = emp_api.post(
        "/api/v1/auth/password/change",
        {
            "current_password": created["temporary_password"],
            "new_password": new_password or PASSWORD,
        },
    )
    assert response.status_code == 200, response.get_json()
    return emp_api, created


def make_super_admin(app, email="ops@fishconnect.example", password=PASSWORD) -> str:
    """Create a super admin directly in the DB; returns the TOTP secret."""
    secret = totp.generate_secret()
    with app.app_context():
        db.session.add(
            User(
                email=email,
                full_name="Platform Operator",
                password_hash=hash_password(password),
                platform_role=PlatformRole.SUPER_ADMIN,
                status=UserStatus.ACTIVE,
                totp_secret_enc=totp.encrypt_secret(secret),
            )
        )
        db.session.commit()
    return secret


def user_by(app, **filters) -> User:
    with app.app_context():
        user = db.session.execute(select(User).filter_by(**filters)).scalar_one()
        db.session.expunge(user)
        return user


def update_user(app, public_id: str, **values) -> None:
    with app.app_context():
        db.session.query(User).filter_by(public_id=public_id).update(values)
        db.session.commit()


def last_email_token(app, template_code: str) -> str:
    with app.app_context():
        message = db.session.execute(
            select(OutboxMessage)
            .where(OutboxMessage.template_code == template_code)
            .order_by(OutboxMessage.id.desc())
            .limit(1)
        ).scalar_one()
        url = next(v for v in message.payload.values() if isinstance(v, str) and "#token=" in v)
    return re.search(r"#token=(.+)$", url).group(1)
