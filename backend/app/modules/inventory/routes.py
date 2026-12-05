"""Stock endpoints for stall staff (SRS M08). The stall is always the one of the
server-resolved tenant; no tenant or stall id is taken from the client.

Permissions (owners have all of them):
* ``stock.view``      stock board, alerts, movements, batches, daily summary, reservations
* ``stock.adjust``    manual adjustments, online buffer / sold-out switch
* ``wastage.record``  wastage and damage
Staff who can record adjustments or wastage can also read what they recorded.
"""

from __future__ import annotations

from flask import Blueprint, jsonify

from app.core.validation import validate_json, validate_query
from app.modules.auth.access import current_user
from app.modules.inventory import adjustments, stock
from app.modules.inventory.schemas import (
    AdjustmentListSchema,
    AdjustmentSchema,
    BatchListSchema,
    DailySummarySchema,
    LossListSchema,
    LossSchema,
    MovementListSchema,
    ReservationListSchema,
    StockListSchema,
    StockSettingsSchema,
)
from app.modules.tenancy.access import (
    current_tenant,
    require_any_tenant_permission,
    require_tenant_permission,
)

bp = Blueprint("stock", __name__, url_prefix="/stall/stock")

VIEW = "stock.view"
ADJUST = "stock.adjust"
WASTAGE = "wastage.record"


@bp.get("")
@require_tenant_permission(VIEW)
@validate_query(StockListSchema)
def list_stock(query):
    return jsonify(stock.list_stock(current_tenant(), query))


@bp.get("/alerts")
@require_tenant_permission(VIEW)
def alerts():
    return jsonify(stock.stock_alerts(current_tenant()))


@bp.get("/movements")
@require_tenant_permission(VIEW)
@validate_query(MovementListSchema)
def movements(query):
    return jsonify(stock.list_movements(current_tenant(), query))


@bp.get("/batches")
@require_tenant_permission(VIEW)
@validate_query(BatchListSchema)
def batches(query):
    return jsonify(stock.list_batches(current_tenant(), query))


@bp.get("/batches/<public_id>")
@require_tenant_permission(VIEW)
def batch(public_id):
    return jsonify({"batch": stock.batch_detail(current_tenant(), public_id)})


@bp.get("/daily-summary")
@require_tenant_permission(VIEW)
@validate_query(DailySummarySchema)
def daily_summary(query):
    return jsonify(stock.daily_summary(current_tenant(), query))


@bp.get("/reservations")
@require_tenant_permission(VIEW)
@validate_query(ReservationListSchema)
def reservations(query):
    return jsonify(stock.list_reservations(current_tenant(), query))


# ---------------------------------------------------------------- adjustments


@bp.post("/adjustments")
@require_tenant_permission(ADJUST)
@validate_json(AdjustmentSchema)
def create_adjustment(body):
    payload, created = adjustments.create_adjustment(current_tenant(), current_user(), body)
    return jsonify({"adjustment": payload}), 201 if created else 200


@bp.get("/adjustments")
@require_any_tenant_permission(VIEW, ADJUST)
@validate_query(AdjustmentListSchema)
def list_adjustments(query):
    return jsonify(adjustments.list_adjustments(current_tenant(), query))


@bp.get("/adjustments/<public_id>")
@require_any_tenant_permission(VIEW, ADJUST)
def get_adjustment(public_id):
    return jsonify({"adjustment": adjustments.get_adjustment(current_tenant(), public_id)})


# ---------------------------------------------------------------- wastage and damage


@bp.post("/wastage")
@require_tenant_permission(WASTAGE)
@validate_json(LossSchema)
def record_wastage(body):
    payload, created = adjustments.record_loss(current_tenant(), current_user(), body)
    return jsonify({"entry": payload}), 201 if created else 200


@bp.get("/wastage")
@require_any_tenant_permission(VIEW, WASTAGE)
@validate_query(LossListSchema)
def list_wastage(query):
    return jsonify(adjustments.list_losses(current_tenant(), query))


@bp.get("/wastage/<public_id>")
@require_any_tenant_permission(VIEW, WASTAGE)
def get_wastage(public_id):
    return jsonify({"entry": adjustments.get_loss(current_tenant(), public_id)})


# ---------------------------------------------------------------- one product


@bp.get("/<product_id>")
@require_tenant_permission(VIEW)
def product_stock(product_id):
    return jsonify(stock.product_stock(current_tenant(), product_id))


@bp.patch("/<product_id>/settings")
@require_tenant_permission(ADJUST)
@validate_json(StockSettingsSchema)
def update_settings(product_id, body):
    return jsonify(
        {"stock": stock.update_settings(current_tenant(), current_user(), product_id, body)}
    )
