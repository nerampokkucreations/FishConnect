"""Supplier, purchase and stock endpoints for stall staff. The stall is always the one of
the server-resolved tenant; no tenant or stall ID is taken from the client.

* ``/stall/suppliers``  read: ``suppliers.manage`` or ``purchases.manage``;
                        write: ``suppliers.manage``.
* ``/stall/purchases``  ``purchases.manage``.
* ``/stall/stock``      ``stock.view`` (read-only; stock changes only through postings).
"""

from __future__ import annotations

from flask import Blueprint, jsonify

from app.core.validation import validate_json, validate_query
from app.modules.auth.access import current_user
from app.modules.inventory import stock
from app.modules.purchasing import purchases, suppliers
from app.modules.purchasing.schemas import (
    HistorySchema,
    PurchaseBodySchema,
    PurchaseCreateSchema,
    PurchaseListSchema,
    StockListSchema,
    SupplierListSchema,
    SupplierSchema,
    VoidSchema,
)
from app.modules.tenancy.access import (
    current_tenant,
    require_any_tenant_permission,
    require_tenant_permission,
)

suppliers_bp = Blueprint("suppliers", __name__, url_prefix="/stall/suppliers")
purchases_bp = Blueprint("purchases", __name__, url_prefix="/stall/purchases")
stock_bp = Blueprint("stock", __name__, url_prefix="/stall/stock")

SUPPLIERS = "suppliers.manage"
PURCHASES = "purchases.manage"
STOCK_VIEW = "stock.view"


# ---------------------------------------------------------------- suppliers


@suppliers_bp.get("")
@require_any_tenant_permission(SUPPLIERS, PURCHASES)
@validate_query(SupplierListSchema)
def list_suppliers(query):
    return jsonify(suppliers.list_suppliers(current_tenant(), query))


@suppliers_bp.post("")
@require_tenant_permission(SUPPLIERS)
@validate_json(SupplierSchema)
def create_supplier(body):
    return jsonify(
        {"supplier": suppliers.create_supplier(current_tenant(), current_user(), body)}
    ), 201


@suppliers_bp.get("/<public_id>")
@require_any_tenant_permission(SUPPLIERS, PURCHASES)
def get_supplier(public_id):
    supplier = suppliers.get_supplier(current_tenant(), public_id)
    return jsonify(
        {
            "supplier": suppliers.supplier_payload(supplier),
            "summary": suppliers.supplier_summary(supplier),
        }
    )


@suppliers_bp.patch("/<public_id>")
@require_tenant_permission(SUPPLIERS)
@validate_json(SupplierSchema, partial=True)
def update_supplier(public_id, body):
    supplier = suppliers.update_supplier(current_tenant(), current_user(), public_id, body)
    return jsonify({"supplier": supplier})


@suppliers_bp.post("/<public_id>/deactivate")
@require_tenant_permission(SUPPLIERS)
def deactivate_supplier(public_id):
    supplier = suppliers.set_supplier_active(current_tenant(), current_user(), public_id, False)
    return jsonify({"supplier": supplier})


@suppliers_bp.post("/<public_id>/activate")
@require_tenant_permission(SUPPLIERS)
def activate_supplier(public_id):
    supplier = suppliers.set_supplier_active(current_tenant(), current_user(), public_id, True)
    return jsonify({"supplier": supplier})


@suppliers_bp.get("/<public_id>/history")
@require_any_tenant_permission(SUPPLIERS, PURCHASES)
@validate_query(HistorySchema)
def supplier_history(public_id, query):
    ctx = current_tenant()
    supplier = suppliers.get_supplier(ctx, public_id)
    return jsonify(
        {
            "supplier": suppliers.supplier_payload(supplier),
            "summary": suppliers.supplier_summary(supplier),
            "products": purchases.supplier_products(ctx, supplier),
            **purchases.list_purchases(ctx, query, supplier=supplier),
        }
    )


# ---------------------------------------------------------------- purchases


@purchases_bp.get("")
@require_tenant_permission(PURCHASES)
@validate_query(PurchaseListSchema)
def list_purchases(query):
    return jsonify(purchases.list_purchases(current_tenant(), query))


@purchases_bp.post("")
@require_tenant_permission(PURCHASES)
@validate_json(PurchaseCreateSchema)
def create_purchase(body):
    payload, created = purchases.create_purchase(current_tenant(), current_user(), body)
    return jsonify({"purchase": payload}), 201 if created else 200


@purchases_bp.get("/<public_id>")
@require_tenant_permission(PURCHASES)
def get_purchase(public_id):
    _, purchase = purchases.get_purchase(current_tenant(), public_id)
    return jsonify({"purchase": purchases.purchase_payload(purchase)})


@purchases_bp.put("/<public_id>")
@require_tenant_permission(PURCHASES)
@validate_json(PurchaseBodySchema)
def update_purchase(public_id, body):
    payload = purchases.update_purchase(current_tenant(), current_user(), public_id, body)
    return jsonify({"purchase": payload})


@purchases_bp.post("/<public_id>/complete")
@require_tenant_permission(PURCHASES)
def complete_purchase(public_id):
    payload = purchases.complete_purchase(current_tenant(), current_user(), public_id)
    return jsonify({"purchase": payload})


@purchases_bp.post("/<public_id>/cancel")
@require_tenant_permission(PURCHASES)
def cancel_purchase(public_id):
    payload = purchases.cancel_purchase(current_tenant(), current_user(), public_id)
    return jsonify({"purchase": payload})


@purchases_bp.post("/<public_id>/void")
@require_tenant_permission(PURCHASES)
@validate_json(VoidSchema)
def void_purchase(public_id, body):
    payload = purchases.void_purchase(current_tenant(), current_user(), public_id, body["reason"])
    return jsonify({"purchase": payload})


# ---------------------------------------------------------------- stock (read-only)


@stock_bp.get("")
@require_tenant_permission(STOCK_VIEW)
@validate_query(StockListSchema)
def list_stock(query):
    return jsonify(stock.list_stock(current_tenant(), query))


@stock_bp.get("/<product_id>")
@require_tenant_permission(STOCK_VIEW)
def product_stock(product_id):
    return jsonify(stock.product_stock(current_tenant(), product_id))
