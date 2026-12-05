"""Database-level guarantees behind access control (defense in depth)."""

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.extensions import db
from app.modules.tenancy.permissions import OWNER_ONLY_CODES, TENANT_PERMISSION_CODES
from tests.helpers import create_employee, register_owner

pytestmark = pytest.mark.db


def _rows(app, sql, **params):
    with app.app_context():
        return db.session.execute(sa.text(sql), params).all()


def test_reference_data_is_seeded(db_app):
    assert {r[0] for r in _rows(db_app, "SELECT code FROM locales")} == {"en", "ml"}
    roles = _rows(db_app, "SELECT code, tenant_id FROM roles")
    assert sorted(roles) == [("EMPLOYEE", None), ("OWNER", None)]
    perms = _rows(db_app, "SELECT code, scope, owner_only FROM permissions")
    assert {p[0] for p in perms} == TENANT_PERMISSION_CODES
    assert {p[0] for p in perms if p[2]} == OWNER_ONLY_CODES
    assert {p[1] for p in perms} == {"TENANT"}


def test_audit_log_is_append_only(api, db_app):
    register_owner(api)
    with db_app.app_context():
        for statement in ("UPDATE audit_logs SET action = 'x'", "DELETE FROM audit_logs"):
            with pytest.raises(DBAPIError, match="append-only"):
                db.session.execute(sa.text(statement))
            db.session.rollback()
        count = db.session.execute(sa.text("SELECT COUNT(*) FROM audit_logs")).scalar_one()
        assert count >= 2


def test_permission_grant_cannot_point_at_another_tenants_membership(api, make_api, db_app):
    register_owner(api, 1)
    create_employee(api, ["orders.view"])
    other = make_api()
    register_owner(other, 2)
    tenants = [r[0] for r in _rows(db_app, "SELECT id FROM tenants ORDER BY id")]
    employee_membership = _rows(
        db_app,
        "SELECT m.id, m.tenant_id FROM tenant_memberships m JOIN roles r ON r.id = m.role_id "
        "WHERE r.code = 'EMPLOYEE'",
    )[0]
    wrong_tenant = next(t for t in tenants if t != employee_membership[1])
    with db_app.app_context(), pytest.raises(IntegrityError):
        db.session.execute(
            sa.text(
                "INSERT INTO membership_permissions "
                "(tenant_id, membership_id, permission_id, granted_by) "
                "VALUES (:t, :m, (SELECT id FROM permissions WHERE code = 'stock.view'), 1)"
            ),
            {"t": wrong_tenant, "m": employee_membership[0]},
        )


@pytest.mark.parametrize(
    "statement",
    [
        # no login identifier at all
        "INSERT INTO users (public_id, password_hash, full_name) VALUES "
        "('01JAAAAAAAAAAAAAAAAAAAAAAA', 'x', 'Nobody')",
        # unknown platform role
        "INSERT INTO users (public_id, email, password_hash, full_name, platform_role) VALUES "
        "('01JAAAAAAAAAAAAAAAAAAAAAAB', 'r@example.com', 'x', 'Root', 'ROOT')",
    ],
)
def test_user_check_constraints(db_app, statement):
    with db_app.app_context(), pytest.raises((IntegrityError, DBAPIError)):
        db.session.execute(sa.text(statement))
