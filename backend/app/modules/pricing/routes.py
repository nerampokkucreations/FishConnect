"""Pricing and preparation endpoints.

* ``/admin/catalog/preparation-styles``   super admin: the style master (M10-F1)
* ``/catalog/preparation-styles``         public: active styles
* ``/stall/products/{id}/preparations``   stall: a product's options (``catalog.manage``);
                                          the charge alone also with ``prices.update``
* ``/stall/prices``                       stall: price board, set / publish / unpublish,
                                          history, counter estimate (``prices.update``)
* ``/stalls/{slug}/prices``, ``/estimate`` public: published prices and estimates

The stall is always the one of the server-resolved tenant (staff) or a visible stall
found by its public slug (customers); no tenant or stall id is taken from the client.
"""

from __future__ import annotations

from flask import Blueprint, jsonify
from sqlalchemy import select

from app.core.validation import validate_json, validate_query
from app.extensions import db
from app.modules.auth.access import current_user, super_admin_required
from app.modules.pricing import estimates, preparations, prices, styles
from app.modules.pricing.schemas import (
    ChargeSchema,
    EstimateSchema,
    HistorySchema,
    OptionsSchema,
    PublishSchema,
    SetPricesSchema,
    StyleCreateSchema,
    StyleListSchema,
    StyleUpdateSchema,
    UnpublishSchema,
)
from app.modules.stalls.errors import StallNotFound
from app.modules.stalls.models import Stall
from app.modules.stalls.public import visible_condition
from app.modules.stalls.services import get_stall
from app.modules.tenancy.access import (
    current_tenant,
    require_any_tenant_permission,
    require_tenant_permission,
)
from app.modules.tenancy.models import Tenant

admin_bp = Blueprint("preparation_styles_admin", __name__, url_prefix="/admin/catalog")
public_styles_bp = Blueprint("preparation_styles_public", __name__, url_prefix="/catalog")
options_bp = Blueprint("product_preparations", __name__, url_prefix="/stall/products")
prices_bp = Blueprint("prices", __name__, url_prefix="/stall/prices")
public_bp = Blueprint("public_prices", __name__, url_prefix="/stalls")

CATALOG = "catalog.manage"
PRICES = "prices.update"


# ---------------------------------------------------------------- styles


@admin_bp.get("/preparation-styles")
@super_admin_required
@validate_query(StyleListSchema)
def admin_list_styles(query):
    return jsonify({"styles": styles.list_styles(include_inactive=query["include_inactive"])})


@admin_bp.post("/preparation-styles")
@super_admin_required
@validate_json(StyleCreateSchema)
def create_style(body):
    return jsonify({"style": styles.create_style(current_user(), body)}), 201


@admin_bp.patch("/preparation-styles/<code>")
@super_admin_required
@validate_json(StyleUpdateSchema)
def update_style(code, body):
    return jsonify({"style": styles.update_style(current_user(), code, body)})


@admin_bp.post("/preparation-styles/<code>/deactivate")
@super_admin_required
def deactivate_style(code):
    return jsonify({"style": styles.set_style_active(current_user(), code, False)})


@admin_bp.post("/preparation-styles/<code>/activate")
@super_admin_required
def activate_style(code):
    return jsonify({"style": styles.set_style_active(current_user(), code, True)})


@public_styles_bp.get("/preparation-styles")
def public_styles():
    return jsonify({"styles": styles.list_styles()})


# ---------------------------------------------------------------- product options


@options_bp.get("/<product_id>/preparations")
@require_any_tenant_permission(CATALOG, PRICES)
def list_options(product_id):
    return jsonify(preparations.list_options(current_tenant(), product_id))


@options_bp.put("/<product_id>/preparations")
@require_tenant_permission(CATALOG)
@validate_json(OptionsSchema)
def replace_options(product_id, body):
    return jsonify(preparations.replace_options(current_tenant(), current_user(), product_id, body))


@options_bp.patch("/<product_id>/preparations/<style_code>")
@require_any_tenant_permission(CATALOG, PRICES)
@validate_json(ChargeSchema)
def update_charge(product_id, style_code, body):
    option = preparations.update_charge(
        current_tenant(), current_user(), product_id, style_code, body
    )
    return jsonify({"option": option})


# ---------------------------------------------------------------- prices (staff)


@prices_bp.get("")
@require_any_tenant_permission(PRICES, CATALOG)
def board():
    return jsonify(prices.price_board(current_tenant()))


@prices_bp.post("")
@require_tenant_permission(PRICES)
@validate_json(SetPricesSchema)
def set_prices(body):
    return jsonify(prices.set_prices(current_tenant(), current_user(), body))


@prices_bp.post("/publish")
@require_tenant_permission(PRICES)
@validate_json(PublishSchema)
def publish(body):
    return jsonify(prices.publish(current_tenant(), current_user(), body))


@prices_bp.post("/unpublish")
@require_tenant_permission(PRICES)
@validate_json(UnpublishSchema)
def unpublish(body):
    return jsonify(prices.unpublish(current_tenant(), current_user(), body))


@prices_bp.get("/history")
@require_any_tenant_permission(PRICES, CATALOG)
@validate_query(HistorySchema)
def history(query):
    return jsonify(prices.price_history(current_tenant(), query))


@prices_bp.post("/estimate")
@require_any_tenant_permission(PRICES, "walkin.sell")
@validate_json(EstimateSchema)
def counter_estimate(body):
    stall = get_stall(current_tenant())
    return jsonify(estimates.estimate(stall, body, channel=estimates.WALKIN))


# ---------------------------------------------------------------- public


def _visible_stall(slug: str) -> Stall:
    stall = db.session.execute(
        select(Stall)
        .join(Tenant, Tenant.id == Stall.tenant_id)
        .where(Stall.slug == slug, visible_condition())
    ).scalar_one_or_none()
    if stall is None:
        raise StallNotFound()
    return stall


@public_bp.get("/<slug>/prices")
def public_prices(slug):
    return jsonify(estimates.public_price_list(_visible_stall(slug)))


@public_bp.post("/<slug>/estimate")
@validate_json(EstimateSchema)
def public_estimate(slug, body):
    return jsonify(estimates.estimate(_visible_stall(slug), body, channel=estimates.ONLINE))
