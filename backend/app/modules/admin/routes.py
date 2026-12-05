"""/api/v1/admin endpoints. Separate from tenant APIs: super admins have no tenant
memberships, and tenant users can never pass ``super_admin_required``."""

from __future__ import annotations

from flask import Blueprint, jsonify
from marshmallow import fields, validate

from app.core.validation import BaseSchema, validate_json, validate_query
from app.modules.admin import services
from app.modules.auth.access import current_user, super_admin_required
from app.modules.auth.schemas import Trimmed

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
