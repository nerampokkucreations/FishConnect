"""Test-only routes used to exercise error handling and validation. Never registered in the app."""

from __future__ import annotations

from flask import Blueprint, Flask, jsonify
from marshmallow import fields, validate

from app.core.errors import BusinessRuleViolation
from app.core.validation import BaseSchema, validate_json, validate_query
from app.modules.auth.access import customer_required
from app.modules.tenancy.access import current_tenant, require_tenant_permission


class EchoSchema(BaseSchema):
    name = fields.String(required=True, validate=validate.Length(min=2, max=80))
    weight_g = fields.Integer(required=True, strict=True, validate=validate.Range(min=1))
    price = fields.Decimal(required=True, places=2, as_string=True, validate=validate.Range(min=0))


class PageQuerySchema(BaseSchema):
    limit = fields.Integer(load_default=20, validate=validate.Range(min=1, max=100))


def register_test_routes(app: Flask) -> None:
    bp = Blueprint("test_support", __name__, url_prefix="/api/v1/_test")

    @bp.post("/echo")
    @validate_json(EchoSchema)
    def echo(body):
        return jsonify(body)

    @bp.get("/page")
    @validate_query(PageQuerySchema)
    def page(query):
        return jsonify(query)

    @bp.get("/boom")
    def boom():
        raise RuntimeError("secret internal detail: password=hunter2")

    @bp.get("/rule")
    def rule():
        raise BusinessRuleViolation(
            "Requested quantity exceeds available stock.",
            code="INSUFFICIENT_STOCK",
            details={"available_g": 800},
        )

    # Stand-ins for future business endpoints, guarded exactly as the real ones will be.
    @bp.get("/tenant/orders")
    @require_tenant_permission("orders.view")
    def tenant_orders():
        return jsonify({"tenant_id": current_tenant().tenant_public_id})

    @bp.post("/tenant/orders/accept")
    @require_tenant_permission("orders.accept_reject")
    def tenant_accept_order():
        return jsonify({"accepted": True})

    @bp.post("/tenant/profile")
    @require_tenant_permission("stall.profile.manage")
    def tenant_profile():
        return jsonify({"saved": True})

    @bp.get("/customer/orders")
    @customer_required
    def customer_orders():
        return jsonify({"orders": []})

    app.register_blueprint(bp)
