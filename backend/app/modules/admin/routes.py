"""/api/v1/admin endpoints. Separate from tenant APIs: super admins have no tenant
memberships, and tenant users can never pass ``super_admin_required``."""

from __future__ import annotations

from flask import Blueprint, jsonify
from marshmallow import fields, validate

from app.core.validation import BaseSchema, validate_json, validate_query
from app.modules.admin import services, tenants
from app.modules.auth.access import current_user, super_admin_required
from app.modules.auth.schemas import Trimmed
from app.modules.tenancy.models import TenantStatus

bp = Blueprint("admin", __name__, url_prefix="/admin")


class UserSearchSchema(BaseSchema):
    q = fields.String(required=True, validate=validate.Length(min=2, max=254))
    limit = fields.Integer(load_default=20, validate=validate.Range(min=1, max=100))


class ReasonSchema(BaseSchema):
    reason = Trimmed(required=True, validate=validate.Length(min=3, max=300))


@bp.get("/users")
@super_admin_required
@validate_query(UserSearchSchema)
def search_users(query):
    return jsonify({"users": services.search_users(query["q"], query["limit"])})


@bp.post("/users/<public_id>/suspend")
@super_admin_required
@validate_json(ReasonSchema)
def suspend_user(public_id, body):
    return jsonify({"user": services.suspend_user(current_user(), public_id, body["reason"])})


@bp.post("/users/<public_id>/reactivate")
@super_admin_required
@validate_json(ReasonSchema)
def reactivate_user(public_id, body):
    return jsonify({"user": services.reactivate_user(current_user(), public_id, body["reason"])})


# ---------------------------------------------------------------- stall registrations


class TenantListSchema(BaseSchema):
    status = fields.String(
        load_default=TenantStatus.PENDING_APPROVAL,
        validate=validate.OneOf(
            [
                TenantStatus.DRAFT,
                TenantStatus.PENDING_APPROVAL,
                TenantStatus.CHANGES_REQUESTED,
                TenantStatus.ACTIVE,
                TenantStatus.REJECTED,
                TenantStatus.SUSPENDED,
                TenantStatus.CLOSED,
            ]
        ),
    )
    limit = fields.Integer(load_default=20, validate=validate.Range(min=1, max=100))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0))


class NoteSchema(BaseSchema):
    note = Trimmed(load_default=None, allow_none=True, validate=validate.Length(max=1000))


class RequiredNoteSchema(BaseSchema):
    note = Trimmed(required=True, validate=validate.Length(min=3, max=1000))


class RejectSchema(RequiredNoteSchema):
    reason_code = fields.String(required=True, validate=validate.OneOf(tenants.REJECT_REASONS))


class SuspendSchema(RequiredNoteSchema):
    reason_code = fields.String(required=True, validate=validate.OneOf(tenants.SUSPEND_REASONS))


@bp.get("/tenants")
@super_admin_required
@validate_query(TenantListSchema)
def list_tenants(query):
    return jsonify(tenants.list_tenants(query["status"], query["limit"], query["offset"]))


@bp.get("/tenants/<public_id>")
@super_admin_required
def tenant_detail(public_id):
    return jsonify({"tenant": tenants.tenant_detail(public_id)})


@bp.post("/tenants/<public_id>/approve")
@super_admin_required
@validate_json(NoteSchema)
def approve_tenant(public_id, body):
    result = tenants.decide(current_user(), public_id, TenantStatus.ACTIVE, note=body["note"])
    return jsonify({"tenant": result})


@bp.post("/tenants/<public_id>/request-changes")
@super_admin_required
@validate_json(RequiredNoteSchema)
def request_changes(public_id, body):
    result = tenants.decide(
        current_user(),
        public_id,
        TenantStatus.CHANGES_REQUESTED,
        reason_code="CHANGES_REQUESTED",
        note=body["note"],
    )
    return jsonify({"tenant": result})


@bp.post("/tenants/<public_id>/reject")
@super_admin_required
@validate_json(RejectSchema)
def reject_tenant(public_id, body):
    result = tenants.decide(
        current_user(),
        public_id,
        TenantStatus.REJECTED,
        reason_code=body["reason_code"],
        note=body["note"],
    )
    return jsonify({"tenant": result})


@bp.post("/tenants/<public_id>/suspend")
@super_admin_required
@validate_json(SuspendSchema)
def suspend_tenant(public_id, body):
    result = tenants.decide(
        current_user(),
        public_id,
        TenantStatus.SUSPENDED,
        reason_code=body["reason_code"],
        note=body["note"],
    )
    return jsonify({"tenant": result})


@bp.post("/tenants/<public_id>/reactivate")
@super_admin_required
@validate_json(RequiredNoteSchema)
def reactivate_tenant(public_id, body):
    result = tenants.decide(
        current_user(), public_id, TenantStatus.ACTIVE, reason_code="REACTIVATED", note=body["note"]
    )
    return jsonify({"tenant": result})
