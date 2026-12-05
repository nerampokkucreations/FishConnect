"""RBAC, tenant isolation, employee permissions, account (de)activation, admin separation."""

import pytest
from sqlalchemy import select

from app.core import totp
from app.extensions import db
from app.modules.platform.models import AuditLog
from app.modules.tenancy.models import (
    MembershipPermission,
    Permission,
    Role,
    Tenant,
    TenantMembership,
)
from tests.helpers import (
    PASSWORD,
    code,
    create_employee,
    customer_payload,
    employee_session,
    make_super_admin,
    register_owner,
    user_by,
)

pytestmark = pytest.mark.db

ORDERS = "/api/v1/_test/tenant/orders"
ACCEPT = "/api/v1/_test/tenant/orders/accept"
PROFILE = "/api/v1/_test/tenant/profile"
EMPLOYEES = "/api/v1/stall/employees"


@pytest.fixture
def owner_a(api):
    user = register_owner(api, 1)
    api.tenant_id = user["memberships"][0]["tenant_id"]
    return api


@pytest.fixture
def owner_b(make_api):
    client = make_api()
    user = register_owner(client, 2)
    client.tenant_id = user["memberships"][0]["tenant_id"]
    return client


@pytest.fixture
def customer(make_api):
    client = make_api()
    assert client.post("/api/v1/auth/register/customer", customer_payload()).status_code == 201
    return client


@pytest.fixture
def admin(make_api, db_app):
    secret = make_super_admin(db_app)
    client = make_api()
    assert client.login("ops@fishconnect.example", totp_code=totp.totp(secret)).status_code == 200
    return client


def _set_tenant_status(app, tenant_public_id: str, status: str) -> None:
    with app.app_context():
        db.session.query(Tenant).filter_by(public_id=tenant_public_id).update({"status": status})
        db.session.commit()


# ---------------------------------------------------------------- owners and tenants


def test_owner_has_every_permission_in_own_stall(owner_a):
    context = owner_a.get("/api/v1/stall/context").get_json()
    assert context["role"] == "OWNER" and context["tenant_id"] == owner_a.tenant_id
    assert "employees.manage" in context["permissions"]
    assert owner_a.get(ORDERS).get_json()["tenant_id"] == owner_a.tenant_id
    assert owner_a.post(PROFILE).status_code == 200


def test_tenant_header_cannot_select_another_tenant(owner_a, owner_b):
    forged = owner_a.get(ORDERS, headers={"X-Tenant-ID": owner_b.tenant_id})
    assert forged.status_code == 403 and code(forged) == "NO_TENANT_ACCESS"
    assert owner_b.tenant_id not in forged.get_data(as_text=True).replace(
        forged.get_json()["error"].get("request_id", ""), ""
    )
    forged_write = owner_a.post(PROFILE, headers={"X-Tenant-ID": owner_b.tenant_id})
    assert code(forged_write) == "NO_TENANT_ACCESS"
    own = owner_a.get(ORDERS, headers={"X-Tenant-ID": owner_a.tenant_id})
    assert own.status_code == 200


def test_owner_cannot_manage_another_stalls_employees(owner_a, owner_b):
    employee_b = create_employee(owner_b, ["orders.view"])["employee"]["id"]
    attempts = [
        owner_a.put(f"{EMPLOYEES}/{employee_b}/permissions", {"permissions": ["stock.view"]}),
        owner_a.post(f"{EMPLOYEES}/{employee_b}/deactivate", {}),
        owner_a.post(f"{EMPLOYEES}/{employee_b}/reset-password"),
    ]
    assert [r.status_code for r in attempts] == [404, 404, 404]
    assert owner_a.get(EMPLOYEES).get_json()["employees"] == []
    listed = owner_b.get(EMPLOYEES).get_json()["employees"]
    assert listed[0]["permissions"] == ["orders.view"] and listed[0]["status"] == "ACTIVE"


def test_customer_cannot_use_stall_or_admin_apis(customer):
    for url in ("/api/v1/stall/context", EMPLOYEES, ORDERS):
        response = customer.get(url)
        assert response.status_code == 403 and code(response) == "NO_TENANT_ACCESS"
    assert customer.get("/api/v1/admin/users?q=ra").status_code == 403
    assert customer.get("/api/v1/_test/customer/orders").status_code == 200


def test_anonymous_requests_are_rejected(api):
    for url in ("/api/v1/stall/context", EMPLOYEES, ORDERS, "/api/v1/admin/users?q=ra"):
        assert api.get(url).status_code == 401


# ---------------------------------------------------------------- employees


def test_new_employee_must_change_temporary_password(owner_a, make_api):
    created = create_employee(owner_a, ["orders.view"])
    assert created["employee"]["username"].startswith("stall1.suresh")
    assert created["employee"]["must_change_password"] is True
    employee = make_api()
    assert (
        employee.login(created["employee"]["username"], created["temporary_password"]).status_code
        == 200
    )
    me = employee.get("/api/v1/auth/me").get_json()["user"]
    assert me["must_change_password"] is True and me["platform_role"] == "NONE"
    blocked = employee.get(ORDERS)
    assert blocked.status_code == 403 and code(blocked) == "PASSWORD_CHANGE_REQUIRED"
    change = employee.post(
        "/api/v1/auth/password/change",
        {"current_password": created["temporary_password"], "new_password": PASSWORD},
    )
    assert change.status_code == 200
    assert employee.get(ORDERS).status_code == 200


def test_employee_only_reaches_granted_features(owner_a, make_api):
    employee, _ = employee_session(make_api, owner_a, ["walkin.sell"])
    accept = employee.post(ACCEPT)  # AC-M03-1
    assert accept.status_code == 403 and code(accept) == "FORBIDDEN"
    assert accept.get_json()["error"]["details"] == {
        "required_permissions": ["orders.accept_reject"]
    }
    assert employee.get(ORDERS).status_code == 403
    assert employee.post(PROFILE).status_code == 403
    context = employee.get("/api/v1/stall/context").get_json()
    assert context["role"] == "EMPLOYEE" and context["permissions"] == ["walkin.sell"]


def test_employee_cannot_manage_employees_or_shop_as_customer(owner_a, make_api):
    employee, _ = employee_session(make_api, owner_a, list(_grantable_sample()))
    assert employee.get(EMPLOYEES).status_code == 403
    assert employee.get("/api/v1/stall/permissions").status_code == 403
    assert (
        employee.post(
            EMPLOYEES, {"full_name": "Mallika", "permissions": ["stock.view"]}
        ).status_code
        == 403
    )
    assert employee.get("/api/v1/_test/customer/orders").status_code == 403
    assert employee.get("/api/v1/admin/users?q=ra").status_code == 403


def _grantable_sample():
    return ("orders.view", "orders.accept_reject", "stock.view", "walkin.sell")


def test_permission_changes_apply_on_next_request(owner_a, make_api):
    employee, created = employee_session(make_api, owner_a, ["walkin.sell"])
    membership = created["employee"]["id"]
    assert employee.get(ORDERS).status_code == 403
    response = owner_a.put(
        f"{EMPLOYEES}/{membership}/permissions", {"permissions": ["orders.view"]}
    )
    assert response.status_code == 200
    assert employee.get(ORDERS).status_code == 200  # no re-login needed
    owner_a.put(f"{EMPLOYEES}/{membership}/permissions", {"permissions": ["stock.view"]})
    assert employee.get(ORDERS).status_code == 403


def test_owner_only_and_unknown_permissions_cannot_be_granted(owner_a):
    for perms in (["employees.manage"], ["orders.view", "subscription.manage"], ["credit.manage"]):
        response = owner_a.post(EMPLOYEES, {"full_name": "Mallika", "permissions": perms})
        assert response.status_code == 422 and code(response) == "PERMISSION_NOT_GRANTABLE"
    unknown = owner_a.post(EMPLOYEES, {"full_name": "Mallika", "permissions": ["admin.everything"]})
    assert unknown.status_code == 400
    empty = owner_a.post(EMPLOYEES, {"full_name": "Mallika", "permissions": []})
    assert empty.status_code == 400
    catalog = owner_a.get("/api/v1/stall/permissions").get_json()["permissions"]
    assert {p["code"] for p in catalog if not p["grantable"]} == {
        "employees.manage",
        "subscription.manage",
        "credit.manage",
    }


def test_owner_only_grant_inserted_behind_the_api_is_ignored(owner_a, make_api, db_app):
    employee, created = employee_session(make_api, owner_a, ["orders.view"])
    with db_app.app_context():
        membership = db.session.execute(
            select(TenantMembership).filter_by(public_id=created["employee"]["id"])
        ).scalar_one()
        perm = db.session.execute(
            select(Permission).filter_by(code="employees.manage")
        ).scalar_one()
        db.session.add(
            MembershipPermission(
                tenant_id=membership.tenant_id,
                membership_id=membership.id,
                permission_id=perm.id,
                granted_by=membership.created_by,
            )
        )
        db.session.commit()
    assert employee.get(EMPLOYEES).status_code == 403


def test_duplicate_employee_mobile_is_rejected(owner_a, customer):
    response = owner_a.post(
        EMPLOYEES, {"full_name": "Mallika", "phone": "9847000001", "permissions": ["stock.view"]}
    )
    assert response.status_code == 409 and code(response) == "MOBILE_IN_USE"


def test_deactivated_employee_is_signed_out_and_cannot_log_in(owner_a, make_api):
    employee, created = employee_session(make_api, owner_a, ["orders.view"])
    membership, username = created["employee"]["id"], created["employee"]["username"]
    response = owner_a.post(f"{EMPLOYEES}/{membership}/deactivate", {"reason": "left the job"})
    assert response.status_code == 200 and response.get_json()["employee"]["status"] == "INACTIVE"

    assert employee.get(ORDERS).status_code == 401  # AC-M03-2
    assert employee.post("/api/v1/auth/refresh").status_code == 401
    assert code(make_api().login(username)) == "ACCOUNT_DEACTIVATED"

    assert owner_a.post(f"{EMPLOYEES}/{membership}/activate", {}).status_code == 200
    again = make_api()
    assert again.login(username).status_code == 200
    assert again.get(ORDERS).status_code == 200


def test_owner_cannot_deactivate_self(owner_a):
    own_membership = owner_a.get("/api/v1/stall/context").get_json()["membership_id"]
    response = owner_a.post(f"{EMPLOYEES}/{own_membership}/deactivate", {})
    assert response.status_code == 422 and code(response) == "SELF_DEACTIVATION"
    bogus = owner_a.post(f"{EMPLOYEES}/not-a-real-id/deactivate", {})
    assert bogus.status_code == 404


def test_owner_resets_employee_password(owner_a, make_api):
    employee, created = employee_session(make_api, owner_a, ["orders.view"])
    membership, username = created["employee"]["id"], created["employee"]["username"]
    response = owner_a.post(f"{EMPLOYEES}/{membership}/reset-password")
    assert response.status_code == 200
    temporary = response.get_json()["temporary_password"]
    assert employee.get(ORDERS).status_code == 401  # sessions revoked
    assert code(make_api().login(username, PASSWORD)) == "INVALID_CREDENTIALS"
    fresh = make_api()
    assert fresh.login(username, temporary).status_code == 200
    assert code(fresh.get(ORDERS)) == "PASSWORD_CHANGE_REQUIRED"


def test_employee_audit_never_contains_the_temporary_password(owner_a, db_app):
    created = create_employee(owner_a, ["orders.view"])
    with db_app.app_context():
        rows = db.session.execute(select(AuditLog)).scalars().all()
        dumped = " ".join(str((r.before_data, r.after_data, r.reason)) for r in rows)
        assert created["temporary_password"] not in dumped
        assert "employee.created" in {r.action for r in rows}
        entry = next(r for r in rows if r.action == "employee.created")
        assert entry.actor_role == "OWNER" and entry.tenant_id is not None


# ---------------------------------------------------------------- tenant status


def test_suspended_tenant_is_read_only_and_closed_tenant_is_blocked(owner_a, db_app):
    _set_tenant_status(db_app, owner_a.tenant_id, "SUSPENDED")
    assert owner_a.get(ORDERS).status_code == 200
    blocked = owner_a.post(PROFILE)
    assert blocked.status_code == 403 and code(blocked) == "TENANT_SUSPENDED"
    _set_tenant_status(db_app, owner_a.tenant_id, "CLOSED")
    assert code(owner_a.get(ORDERS)) == "TENANT_CLOSED"


def test_user_in_two_stalls_must_select_one(owner_a, owner_b, db_app):
    """Owner A also works as an employee at stall B (memberships come only from the DB)."""
    user_a = user_by(db_app, email="owner1@example.com")
    with db_app.app_context():
        tenant_b = db.session.execute(
            select(Tenant).filter_by(public_id=owner_b.tenant_id)
        ).scalar_one()
        employee_role = db.session.execute(select(Role).filter_by(code="EMPLOYEE")).scalar_one()
        db.session.add(
            TenantMembership(
                tenant_id=tenant_b.id,
                user_id=user_a.id,
                role_id=employee_role.id,
                created_by=tenant_b.created_by,
            )
        )
        db.session.commit()
    ambiguous = owner_a.get(ORDERS)
    assert ambiguous.status_code == 400 and code(ambiguous) == "TENANT_SELECTION_REQUIRED"
    assert owner_a.get(ORDERS, headers={"X-Tenant-ID": owner_a.tenant_id}).status_code == 200
    # in stall B the same user has only the (empty) employee grants
    as_employee = owner_a.get(ORDERS, headers={"X-Tenant-ID": owner_b.tenant_id})
    assert as_employee.status_code == 403 and code(as_employee) == "FORBIDDEN"


# ---------------------------------------------------------------- super admin


def test_admin_apis_are_super_admin_only(admin, owner_a, customer, make_api):
    assert admin.get("/api/v1/admin/users?q=Rajan").status_code == 200
    assert owner_a.get("/api/v1/admin/users?q=Rajan").status_code == 403
    employee, _ = employee_session(make_api, owner_a, ["orders.view"])
    assert employee.get("/api/v1/admin/users?q=Rajan").status_code == 403
    # super-admin permissions are separate: no tenant access through stall APIs
    assert code(admin.get("/api/v1/stall/context")) == "NO_TENANT_ACCESS"
    assert code(admin.get(ORDERS, headers={"X-Tenant-ID": owner_a.tenant_id})) == "NO_TENANT_ACCESS"
    assert admin.get("/api/v1/_test/customer/orders").status_code == 403
    assert admin.get("/api/v1/auth/me").get_json()["user"]["memberships"] == []


def test_admin_suspends_and_reactivates_a_user(admin, customer, make_api):
    found = admin.get("/api/v1/admin/users?q=9847000001").get_json()["users"]
    assert len(found) == 1
    user_id = found[0]["id"]
    no_reason = admin.post(f"/api/v1/admin/users/{user_id}/suspend", {})
    assert no_reason.status_code == 400
    response = admin.post(f"/api/v1/admin/users/{user_id}/suspend", {"reason": "fraud report"})
    assert response.status_code == 200 and response.get_json()["user"]["status"] == "SUSPENDED"
    assert customer.get("/api/v1/auth/me").status_code == 401
    assert code(make_api().login("9847000001")) == "ACCOUNT_SUSPENDED"
    admin.post(f"/api/v1/admin/users/{user_id}/reactivate", {"reason": "cleared"})
    assert make_api().login("9847000001").status_code == 200


def test_admin_cannot_suspend_admins_or_self(admin):
    me = admin.get("/api/v1/auth/me").get_json()["user"]["id"]
    response = admin.post(f"/api/v1/admin/users/{me}/suspend", {"reason": "oops"})
    assert response.status_code == 422 and code(response) == "ADMIN_ACCOUNT_PROTECTED"
    missing = admin.post(
        "/api/v1/admin/users/01JABCDEFGHJKMNPQRSTVWXYZ0/suspend", {"reason": "x" * 5}
    )
    assert missing.status_code == 404
