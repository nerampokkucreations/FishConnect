"""/api/v1/stall endpoints for stall staff (owner and employees)."""

from __future__ import annotations

from flask import Blueprint, jsonify

from app.core.errors import NotFound
from app.core.ids import is_ulid
from app.core.validation import validate_json
from app.modules.auth.access import current_user
from app.modules.tenancy import services
from app.modules.tenancy.access import (
    current_tenant,
    require_tenant_permission,
    tenant_member_required,
)
from app.modules.tenancy.permissions import TENANT_PERMISSIONS
from app.modules.tenancy.schemas import (
    CreateEmployeeSchema,
    PermissionsSchema,
    StatusChangeSchema,
)

bp = Blueprint("stall", __name__, url_prefix="/stall")

MANAGE_EMPLOYEES = "employees.manage"


def _membership_id(value: str) -> str:
    if not is_ulid(value):
        raise NotFound("Employee not found.")
    return value


@bp.get("/context")
@tenant_member_required
def context():
    """The caller's role and effective permissions in the selected stall."""
    return jsonify(current_tenant().as_dict())


@bp.get("/permissions")
@require_tenant_permission(MANAGE_EMPLOYEES)
def permission_catalog():
    return jsonify(
        {
            "permissions": [
                {
                    "code": p.code,
                    "description": p.description,
                    "grantable": not p.owner_only,
                    "suggested": p.suggested,
                }
                for p in TENANT_PERMISSIONS
            ]
        }
    )


@bp.get("/employees")
@require_tenant_permission(MANAGE_EMPLOYEES)
def list_employees():
    return jsonify({"employees": services.list_employees(current_tenant())})


@bp.post("/employees")
@require_tenant_permission(MANAGE_EMPLOYEES)
@validate_json(CreateEmployeeSchema)
def create_employee(body):
    employee, temporary_password = services.create_employee(current_tenant(), current_user(), body)
    # Shown once so the owner can share it; never stored or logged in clear text.
    return jsonify({"employee": employee, "temporary_password": temporary_password}), 201


@bp.put("/employees/<membership_id>/permissions")
@require_tenant_permission(MANAGE_EMPLOYEES)
@validate_json(PermissionsSchema)
def update_permissions(membership_id, body):
    employee = services.update_permissions(
        current_tenant(), current_user(), _membership_id(membership_id), body["permissions"]
    )
    return jsonify({"employee": employee})


@bp.post("/employees/<membership_id>/deactivate")
@require_tenant_permission(MANAGE_EMPLOYEES)
@validate_json(StatusChangeSchema)
def deactivate_employee(membership_id, body):
    employee = services.set_employee_status(
        current_tenant(),
        current_user(),
        _membership_id(membership_id),
        active=False,
        reason=body.get("reason"),
    )
    return jsonify({"employee": employee})


@bp.post("/employees/<membership_id>/activate")
@require_tenant_permission(MANAGE_EMPLOYEES)
@validate_json(StatusChangeSchema)
def activate_employee(membership_id, body):
    employee = services.set_employee_status(
        current_tenant(),
        current_user(),
        _membership_id(membership_id),
        active=True,
        reason=body.get("reason"),
    )
    return jsonify({"employee": employee})


@bp.post("/employees/<membership_id>/reset-password")
@require_tenant_permission(MANAGE_EMPLOYEES)
def reset_employee_password(membership_id):
    temporary_password = services.reset_employee_password(
        current_tenant(), current_user(), _membership_id(membership_id)
    )
    return jsonify({"temporary_password": temporary_password})
