"""Walk-in sale endpoints (SRS M11), all under ``/stall/sales``.

* ``POST /``               record a sale (``walkin.sell``); a repeated client_txn_id
                           returns the original sale with 200
* ``GET /``, ``GET /{id}`` sales and receipts
* ``POST /{id}/void``      same-day void (``sales.void``)
* ``GET /daily-summary``   the day's totals by payment method, staff and product
* ``GET|PUT /settings``    counter settings (``stall.settings.manage``)
"""

from __future__ import annotations

from flask import Blueprint, jsonify

from app.core.validation import validate_json, validate_query
from app.modules.auth.access import current_user
from app.modules.sales import services
from app.modules.sales.schemas import (
    DailySchema,
    SaleCreateSchema,
    SaleListSchema,
    SalesSettingsSchema,
    VoidSchema,
)
from app.modules.tenancy.access import (
    current_tenant,
    require_any_tenant_permission,
    require_tenant_permission,
)

sales_bp = Blueprint("walkin_sales", __name__, url_prefix="/stall/sales")

SELL, VOID, REPORTS = "walkin.sell", "sales.void", "reports.sales.view"


@sales_bp.post("")
@require_tenant_permission(SELL)
@validate_json(SaleCreateSchema)
def create_sale(body):
    sale, created = services.create_sale(current_tenant(), current_user(), body)
    return jsonify({"sale": sale}), 201 if created else 200


@sales_bp.get("")
@require_any_tenant_permission(SELL, VOID, REPORTS)
@validate_query(SaleListSchema)
def list_sales(query):
    return jsonify(services.list_sales(current_tenant(), query))


@sales_bp.get("/daily-summary")
@require_any_tenant_permission(SELL, REPORTS)
@validate_query(DailySchema)
def daily_summary(query):
    return jsonify(services.daily_summary(current_tenant(), query["date"]))


@sales_bp.get("/settings")
@require_any_tenant_permission("stall.settings.manage", SELL)
def get_settings():
    return jsonify({"settings": services.get_settings(current_tenant())})


@sales_bp.put("/settings")
@require_tenant_permission("stall.settings.manage")
@validate_json(SalesSettingsSchema)
def update_settings(body):
    settings = services.update_settings(current_tenant(), current_user(), body)
    return jsonify({"settings": settings})


@sales_bp.get("/<sale_id>")
@require_any_tenant_permission(SELL, VOID, REPORTS)
def get_sale(sale_id):
    return jsonify({"sale": services.get_sale(current_tenant(), sale_id)})


@sales_bp.post("/<sale_id>/void")
@require_tenant_permission(VOID)
@validate_json(VoidSchema)
def void_sale(sale_id, body):
    return jsonify(
        {"sale": services.void_sale(current_tenant(), current_user(), sale_id, body["reason"])}
    )
