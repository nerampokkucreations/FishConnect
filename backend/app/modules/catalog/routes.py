"""Catalog endpoints.

* ``/admin/catalog/...``  super admin: categories and the species master (BR-M04-8).
* ``/stall/products/...`` stall staff: the stall's own products. Reading needs membership;
  changes need ``catalog.manage`` (owners always hold it; employees only when granted). The
  stall is always the one of the server-resolved tenant - never an ID from the client.
* ``/catalog/...``        public, read-only: active categories and species search.
"""

from __future__ import annotations

from flask import Blueprint, current_app, jsonify, make_response, request

from app.core.validation import validate_json, validate_query
from app.modules.auth.access import current_user, super_admin_required
from app.modules.catalog import master, products
from app.modules.catalog.schemas import (
    AdminSpeciesSearchSchema,
    CategoryCreateSchema,
    CategoryUpdateSchema,
    ProductListSchema,
    ProductSchema,
    ProductUpdateSchema,
    SpeciesSchema,
    SpeciesSearchSchema,
)
from app.modules.images.services import read_upload
from app.modules.tenancy.access import (
    current_tenant,
    require_tenant_permission,
    tenant_member_required,
)

admin_bp = Blueprint("catalog_admin", __name__, url_prefix="/admin/catalog")
stall_bp = Blueprint("catalog_stall", __name__, url_prefix="/stall/products")
public_bp = Blueprint("catalog_public", __name__, url_prefix="/catalog")

CATALOG = "catalog.manage"


def _image_upload() -> bytes:
    # Allow image-sized bodies on upload endpoints only (the API default is 1 MiB).
    request.max_content_length = current_app.config["MAX_IMAGE_BYTES"] + 64 * 1024
    return read_upload(request.files.get("file"))


# ---------------------------------------------------------------- admin: categories


@admin_bp.get("/categories")
@super_admin_required
def admin_list_categories():
    return jsonify({"categories": master.list_categories(include_inactive=True)})


@admin_bp.post("/categories")
@super_admin_required
@validate_json(CategoryCreateSchema)
def create_category(body):
    return jsonify({"category": master.create_category(current_user(), body)}), 201


@admin_bp.patch("/categories/<code>")
@super_admin_required
@validate_json(CategoryUpdateSchema)
def update_category(code, body):
    return jsonify({"category": master.update_category(current_user(), code, body)})


@admin_bp.post("/categories/<code>/deactivate")
@super_admin_required
def deactivate_category(code):
    return jsonify({"category": master.set_category_active(current_user(), code, False)})


@admin_bp.post("/categories/<code>/activate")
@super_admin_required
def activate_category(code):
    return jsonify({"category": master.set_category_active(current_user(), code, True)})


# ---------------------------------------------------------------- admin: species


@admin_bp.get("/species")
@super_admin_required
@validate_query(AdminSpeciesSearchSchema)
def admin_search_species(query):
    return jsonify(master.search_species(query, include_inactive=query["include_inactive"]))


@admin_bp.post("/species")
@super_admin_required
@validate_json(SpeciesSchema)
def create_species(body):
    return jsonify({"species": master.create_species(current_user(), body)}), 201


@admin_bp.get("/species/<public_id>")
@super_admin_required
def admin_get_species(public_id):
    return jsonify({"species": master.species_payload(master.get_species(public_id))})


@admin_bp.patch("/species/<public_id>")
@super_admin_required
@validate_json(SpeciesSchema, partial=True)
def update_species(public_id, body):
    return jsonify({"species": master.update_species(current_user(), public_id, body)})


@admin_bp.post("/species/<public_id>/deactivate")
@super_admin_required
def deactivate_species(public_id):
    return jsonify({"species": master.set_species_active(current_user(), public_id, False)})


@admin_bp.post("/species/<public_id>/activate")
@super_admin_required
def activate_species(public_id):
    return jsonify({"species": master.set_species_active(current_user(), public_id, True)})


@admin_bp.put("/species/<public_id>/image")
@super_admin_required
def set_species_image(public_id):
    data = _image_upload()
    return jsonify({"species": master.set_species_image(current_user(), public_id, data)})


# ---------------------------------------------------------------- public master data


@public_bp.get("/categories")
def public_categories():
    return jsonify({"categories": master.list_categories()})


@public_bp.get("/species")
@validate_query(SpeciesSearchSchema)
def public_species(query):
    return jsonify(master.search_species(query))


# ---------------------------------------------------------------- stall products


@stall_bp.get("")
@tenant_member_required
@validate_query(ProductListSchema)
def list_products(query):
    return jsonify(products.list_products(current_tenant(), query))


@stall_bp.post("")
@require_tenant_permission(CATALOG)
@validate_json(ProductSchema)
def create_product(body):
    product = products.create_product(current_tenant(), current_user(), body)
    return jsonify({"product": product}), 201


@stall_bp.get("/<public_id>")
@tenant_member_required
def get_product(public_id):
    return jsonify({"product": products.product_detail(current_tenant(), public_id)})


@stall_bp.patch("/<public_id>")
@require_tenant_permission(CATALOG)
@validate_json(ProductUpdateSchema, partial=True)
def update_product(public_id, body):
    product = products.update_product(current_tenant(), current_user(), public_id, body)
    return jsonify({"product": product})


@stall_bp.post("/<public_id>/deactivate")
@require_tenant_permission(CATALOG)
def deactivate_product(public_id):
    product = products.set_product_active(current_tenant(), current_user(), public_id, False)
    return jsonify({"product": product})


@stall_bp.post("/<public_id>/activate")
@require_tenant_permission(CATALOG)
def activate_product(public_id):
    product = products.set_product_active(current_tenant(), current_user(), public_id, True)
    return jsonify({"product": product})


@stall_bp.post("/<public_id>/photos")
@require_tenant_permission(CATALOG)
def add_product_photo(public_id):
    data = _image_upload()
    product = products.add_photo(current_tenant(), current_user(), public_id, data)
    return jsonify({"product": product}), 201


@stall_bp.delete("/<public_id>/photos/<media_id>")
@require_tenant_permission(CATALOG)
def delete_product_photo(public_id, media_id):
    products.delete_photo(current_tenant(), current_user(), public_id, media_id)
    return make_response("", 204)
