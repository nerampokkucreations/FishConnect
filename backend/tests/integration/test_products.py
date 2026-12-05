"""Stall products: create, edit, names, grades, units, photos, activation, search (M04/M05)."""

from urllib.parse import urlencode

import pytest
import sqlalchemy as sa

from app.extensions import db
from tests.catalog_helpers import (
    ADMIN,
    PRODUCTS,
    create_product,
    owner_with_stall,
    seed_catalog,
    upload_product_photo,
)
from tests.helpers import code
from tests.stall_helpers import admin_client, image_bytes, verified_owner

pytestmark = pytest.mark.db


@pytest.fixture
def admin(db_app, make_api):
    return admin_client(db_app, make_api)


@pytest.fixture
def catalog(admin):
    return seed_catalog(admin)


@pytest.fixture
def owner(api, db_app, catalog):
    return owner_with_stall(api, db_app)


def _patch(client, product_id, **fields):
    return client.request("PATCH", f"{PRODUCTS}/{product_id}", json=fields)


def _list(client, **params):
    response = client.get(f"{PRODUCTS}?{urlencode(params)}")
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def _names(client, **params):
    return [p["display_name"]["en"] for p in _list(client, **params)["products"]]


# ---------------------------------------------------------------- create


def test_add_product_from_species_with_defaults(owner, catalog):
    product = create_product(owner, catalog["mathi"])
    assert product["species"]["name"] == {"en": "Mathi", "ml": "മത്തി"}
    assert product["species"]["category"]["code"] == "SEA_FISH"
    assert product["display_name"] == {"en": "Mathi", "ml": "മത്തി"}
    assert product["sale_unit"] == "KG" and product["stock_unit"] == "G"
    assert product["billing_basis"] == "GROSS" and product["form"] == "FRESH"
    assert (product["min_qty"], product["qty_step"]) == ("0.250", "0.250")
    assert product["max_qty_per_order"] is None
    assert product["show_online"] and product["sell_walkin"] and product["is_active"]
    assert product["is_locked"] is False
    assert product["photos"] == [] and product["image_url"] is None


def test_all_example_products_can_be_added(owner, catalog):
    specs = {
        "mathi": {"size_grade": "small"},
        "ayala": {
            "size_grade": "Medium",
            "min_qty": "0.500",
            "qty_step": "0.250",
            "max_qty_per_order": "5",
        },
        "neymeen": {"size_grade": "LARGE", "description_en": "Steaks cut to order."},
        "choora": {},
        "chemmeen": {"size_grade": "30-40/kg"},
        "karimeen": {"approx_piece_weight_kg": "0.250", "min_qty": "0.500"},
        "njandu": {"sale_unit": "PIECE_FIXED", "max_qty_per_order": 10},
    }
    created = {key: create_product(owner, catalog[key], **fields) for key, fields in specs.items()}
    assert created["mathi"]["size_grade"] == "SMALL"
    assert created["mathi"]["display_name"] == {"en": "Mathi — Small", "ml": "മത്തി — ചെറുത്"}
    assert created["ayala"]["display_name"]["ml"] == "അയല — ഇടത്തരം"  # BR-M04-7
    assert (created["ayala"]["min_qty"], created["ayala"]["max_qty_per_order"]) == (
        "0.500",
        "5.000",
    )
    assert created["neymeen"]["description"]["en"] == "Steaks cut to order."
    assert created["chemmeen"]["display_name"]["en"] == "Chemmeen — 30-40/kg"
    # Karimeen defaults to PIECE_WEIGHED from the species master
    assert created["karimeen"]["sale_unit"] == "PIECE_WEIGHED"
    assert created["karimeen"]["stock_unit"] == "G"
    assert created["karimeen"]["approx_piece_weight_kg"] == "0.250"
    assert created["njandu"]["stock_unit"] == "PC"
    assert (created["njandu"]["min_qty"], created["njandu"]["max_qty_per_order"]) == ("1", "10")
    listed = _list(owner)
    assert len(listed["products"]) == 7
    assert listed["counts"] == {"active": 7, "inactive": 0}


def test_english_and_malayalam_name_overrides(owner, catalog):
    product = create_product(
        owner,
        catalog["neymeen"],
        size_grade="LARGE",
        display_name_en="Neymeen steaks",
        display_name_ml="നെയ്മീൻ കഷ്ണം",
        description_ml="ദിവസവും പുതിയത്",
    )
    assert product["display_name"] == {"en": "Neymeen steaks", "ml": "നെയ്മീൻ കഷ്ണം"}
    assert product["description"]["ml"] == "ദിവസവും പുതിയത്"
    # Clearing the overrides falls back to species name + grade
    cleared = _patch(owner, product["id"], display_name_en=None, display_name_ml=None)
    assert cleared.get_json()["product"]["display_name"] == {
        "en": "Neymeen — Large",
        "ml": "നെയ്മീൻ — വലുത്",
    }
    assert cleared.get_json()["product"]["description"]["ml"] == "ദിവസവും പുതിയത്"
    english_in_ml = _patch(owner, product["id"], display_name_ml="Neymeen")
    assert code(english_in_ml) == "VALIDATION_FAILED"


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"min_qty": "0.300", "qty_step": "0.250"}, "STEP_MISMATCH"),
        ({"min_qty": "1", "max_qty_per_order": "0.500"}, "VALIDATION_FAILED"),
        ({"max_qty_per_order": "900"}, "VALIDATION_FAILED"),  # above 500 kg cap
        ({"sale_unit": "PIECE_FIXED", "min_qty": "1.5"}, "VALIDATION_FAILED"),
        ({"sale_unit": "PIECE_WEIGHED"}, "VALIDATION_FAILED"),  # needs piece weight
        ({"sale_unit": "PIECE_WEIGHED", "approx_piece_weight_kg": "25"}, "VALIDATION_FAILED"),
        ({"sale_unit": "PACK"}, "VALIDATION_FAILED"),  # needs net weight
        ({"billing_basis": "NET"}, "NET_REQUIRES_PREPARATION"),
        ({"form": "FROZEN"}, "VALIDATION_FAILED"),
        ({"size_grade": "x" * 31}, "VALIDATION_FAILED"),
        ({"sale_unit": "LITRE"}, "VALIDATION_FAILED"),
    ],
)
def test_product_validation(owner, catalog, fields, error):
    response = owner.post(PRODUCTS, {"species": catalog["ayala"], **fields})
    assert code(response) == error, response.get_json()
    assert _list(owner)["products"] == []


def test_step_mismatch_suggests_a_valid_minimum(owner, catalog):
    response = owner.post(
        PRODUCTS, {"species": catalog["ayala"], "min_qty": "0.600", "qty_step": "0.250"}
    )
    assert response.get_json()["error"]["details"]["fields"]["min_qty"] == ["Try 0.5."]


def test_pack_product(owner, catalog):
    product = create_product(
        owner, catalog["chemmeen"], sale_unit="PACK", pack_net_weight_kg="0.500", size_grade="X"
    )
    assert product["stock_unit"] == "PC" and product["pack_net_weight_kg"] == "0.500"


def test_duplicate_species_grade_form_is_rejected(owner, catalog):
    first = create_product(owner, catalog["ayala"], size_grade="MEDIUM")
    dup = owner.post(PRODUCTS, {"species": catalog["ayala"], "size_grade": "medium"})
    assert dup.status_code == 409 and code(dup) == "PRODUCT_DUPLICATE"
    assert dup.get_json()["error"]["details"]["existing_product_id"] == first["id"]
    # Other grades and forms are separate products (BR-M04-2)
    create_product(owner, catalog["ayala"], size_grade="LARGE")
    create_product(owner, catalog["ayala"], size_grade="MEDIUM", form="DRIED")
    create_product(owner, catalog["ayala"])  # ungraded
    clash = _patch(owner, first["id"], size_grade="LARGE")
    assert code(clash) == "PRODUCT_DUPLICATE"


def test_unknown_or_unavailable_species_is_rejected(owner, admin, catalog):
    missing = owner.post(PRODUCTS, {"species": "01JBZ3M5Q8W4E2R6T7Y9V0A1BP"})
    assert missing.status_code == 404 and code(missing) == "SPECIES_NOT_FOUND"
    admin.post(f"{ADMIN}/species/{catalog['choora']}/deactivate")
    assert code(owner.post(PRODUCTS, {"species": catalog["choora"]})) == "SPECIES_INACTIVE"
    admin.post(f"{ADMIN}/categories/CRAB/deactivate")
    assert code(owner.post(PRODUCTS, {"species": catalog["njandu"]})) == "CATEGORY_INACTIVE"


def test_products_need_a_registered_stall(api, db_app, catalog):
    verified_owner(api, db_app, 1)
    response = api.post(PRODUCTS, {"species": catalog["ayala"]})
    assert response.status_code == 404 and code(response) == "STALL_NOT_FOUND"
    assert code(api.get(PRODUCTS)) == "STALL_NOT_FOUND"


# ---------------------------------------------------------------- edit


def test_edit_product_grade_units_and_flags(owner, catalog, db_app):
    product = create_product(owner, catalog["ayala"], size_grade="MEDIUM")
    response = _patch(
        owner,
        product["id"],
        size_grade="JUMBO",
        min_qty="1",
        qty_step="0.500",
        max_qty_per_order="10",
        show_online=False,
        sort_order=3,
        description_en="Jumbo Ayala from Neendakara.",
    )
    assert response.status_code == 200, response.get_json()
    edited = response.get_json()["product"]
    assert edited["display_name"]["en"] == "Ayala — Jumbo"
    assert (edited["min_qty"], edited["qty_step"], edited["max_qty_per_order"]) == (
        "1.000",
        "0.500",
        "10.000",
    )
    assert edited["show_online"] is False and edited["sort_order"] == 3

    # Switching to a counted unit resets quantities to the piece defaults
    pieces = _patch(owner, product["id"], sale_unit="PIECE_FIXED").get_json()["product"]
    assert (pieces["stock_unit"], pieces["min_qty"], pieces["qty_step"]) == ("PC", "1", "1")
    assert pieces["max_qty_per_order"] is None

    with db_app.app_context():
        actions = list(
            db.session.execute(
                sa.text("SELECT action FROM audit_logs WHERE entity_public_id = :p ORDER BY id"),
                {"p": product["id"]},
            ).scalars()
        )
    assert actions == [
        "catalog.product_created",
        "catalog.product_updated",
        "catalog.product_updated",
    ]


def test_locked_product_keeps_sale_unit_and_basis(owner, catalog, db_app):
    """AC-M04-2: once sold (is_locked), unit and basis can't change; other edits can."""
    product = create_product(owner, catalog["ayala"])
    with db_app.app_context():
        db.session.execute(
            sa.text("UPDATE products SET is_locked = 1 WHERE public_id = :p"), {"p": product["id"]}
        )
        db.session.commit()
    locked = _patch(owner, product["id"], sale_unit="PIECE_FIXED")
    assert locked.status_code == 422 and code(locked) == "PRODUCT_LOCKED_FIELD"
    same = _patch(owner, product["id"], sale_unit="KG", min_qty="0.500")
    assert same.status_code == 200
    detail = owner.get(f"{PRODUCTS}/{product['id']}").get_json()["product"]
    assert detail["sale_unit"] == "KG" and detail["min_qty"] == "0.500"
    assert detail["is_locked"] is True


def test_species_cannot_be_changed_and_ids_are_validated(owner, catalog):
    product = create_product(owner, catalog["ayala"])
    response = _patch(owner, product["id"], species=catalog["mathi"])
    assert code(response) == "VALIDATION_FAILED"
    assert owner.get(f"{PRODUCTS}/not-a-product").status_code == 404
    assert _patch(owner, "01JBZ3M5Q8W4E2R6T7Y9V0A1BP", sort_order=1).status_code == 404


# ---------------------------------------------------------------- activation


def test_deactivate_and_reactivate_product(owner, admin, catalog):
    product = create_product(owner, catalog["choora"])
    off = owner.post(f"{PRODUCTS}/{product['id']}/deactivate")
    assert off.status_code == 200 and off.get_json()["product"]["is_active"] is False
    assert _names(owner, status="active") == []
    assert _names(owner, status="inactive") == ["Choora"]
    assert _list(owner)["counts"] == {"active": 0, "inactive": 1}

    admin.post(f"{ADMIN}/species/{catalog['choora']}/deactivate")
    blocked = owner.post(f"{PRODUCTS}/{product['id']}/activate")
    assert code(blocked) == "SPECIES_INACTIVE"
    admin.post(f"{ADMIN}/species/{catalog['choora']}/activate")
    on = owner.post(f"{PRODUCTS}/{product['id']}/activate")
    assert on.get_json()["product"]["is_active"] is True
    # Products are never deleted (BR-M04-4)
    assert owner.request("DELETE", f"{PRODUCTS}/{product['id']}").status_code == 405


def test_deactivating_a_species_keeps_existing_products(owner, admin, catalog):
    product = create_product(owner, catalog["mathi"])
    admin.post(f"{ADMIN}/species/{catalog['mathi']}/deactivate")
    detail = owner.get(f"{PRODUCTS}/{product['id']}").get_json()["product"]
    assert detail["is_active"] is True and detail["species"]["is_active"] is False


# ---------------------------------------------------------------- photos


def test_product_photos_upload_limit_and_delete(owner, catalog, make_api):
    product = create_product(owner, catalog["karimeen"], approx_piece_weight_kg="0.300")
    for _ in range(4):
        response = upload_product_photo(owner, product["id"], image_bytes())
        assert response.status_code == 201, response.get_json()
    photos = response.get_json()["product"]["photos"]
    assert len(photos) == 4
    assert response.get_json()["product"]["image_url"] == photos[0]["url"]
    full = upload_product_photo(owner, product["id"], image_bytes("PNG"))
    assert full.status_code == 422 and code(full) == "PHOTO_LIMIT_REACHED"

    served = owner.get(photos[0]["url"])
    assert served.status_code == 200 and served.headers["Content-Type"] == "image/webp"
    assert served.headers["Cache-Control"] == "private, no-store"
    served.close()
    # Products aren't on the marketplace yet: photos are private to the stall's staff
    assert make_api().get(photos[0]["url"]).status_code == 404

    gone = owner.request("DELETE", f"{PRODUCTS}/{product['id']}/photos/{photos[0]['id']}")
    assert gone.status_code == 204
    assert owner.get(photos[0]["url"]).status_code == 404
    remaining = owner.get(f"{PRODUCTS}/{product['id']}").get_json()["product"]["photos"]
    assert [p["id"] for p in remaining] == [p["id"] for p in photos[1:]]
    again = owner.request("DELETE", f"{PRODUCTS}/{product['id']}/photos/{photos[0]['id']}")
    assert again.status_code == 404


def test_species_image_is_used_until_the_product_has_photos(owner, admin, catalog):
    from tests.catalog_helpers import upload_species_image

    species = upload_species_image(admin, catalog["ayala"], image_bytes()).get_json()["species"]
    product = create_product(owner, catalog["ayala"])
    assert product["image_url"] == species["image_url"]


def test_product_photo_must_be_an_image(owner, catalog):
    product = create_product(owner, catalog["ayala"])
    bad = upload_product_photo(owner, product["id"], b"GIF89a not really")
    assert bad.status_code == 400 and code(bad) == "UPLOAD_INVALID"
    assert owner.get(f"{PRODUCTS}/{product['id']}").get_json()["product"]["photos"] == []


# ---------------------------------------------------------------- search and filter


@pytest.fixture
def stocked(owner, catalog):
    create_product(owner, catalog["mathi"], size_grade="SMALL", sort_order=1)
    create_product(owner, catalog["ayala"], size_grade="MEDIUM", sort_order=2)
    create_product(owner, catalog["ayala"], size_grade="LARGE", sort_order=3, show_online=False)
    create_product(owner, catalog["chemmeen"], size_grade="30-40/kg", sort_order=4)
    create_product(
        owner,
        catalog["njandu"],
        sale_unit="PIECE_FIXED",
        sort_order=5,
        display_name_en="Live mud crab",
    )
    dried = create_product(owner, catalog["mathi"], form="DRIED", sort_order=6)
    owner.post(f"{PRODUCTS}/{dried['id']}/deactivate")
    return owner


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        (
            {},
            [
                "Mathi — Small",
                "Ayala — Medium",
                "Ayala — Large",
                "Chemmeen — 30-40/kg",
                "Live mud crab",
                "Mathi",
            ],
        ),
        ({"q": "ayala"}, ["Ayala — Medium", "Ayala — Large"]),
        ({"q": "അയല"}, ["Ayala — Medium", "Ayala — Large"]),
        ({"q": "chaala"}, ["Mathi — Small", "Mathi"]),
        ({"q": "prawn"}, ["Chemmeen — 30-40/kg"]),
        ({"q": "mud"}, ["Live mud crab"]),  # name override, and the "Mud crab" alias
        ({"category": "SEA_FISH"}, ["Mathi — Small", "Ayala — Medium", "Ayala — Large", "Mathi"]),
        (
            {"status": "active", "category": "SEA_FISH"},
            ["Mathi — Small", "Ayala — Medium", "Ayala — Large"],
        ),
        ({"show_online": "false"}, ["Ayala — Large"]),
        ({"sale_unit": "PIECE_FIXED"}, ["Live mud crab"]),
        ({"form": "DRIED"}, ["Mathi"]),
        ({"size_grade": "medium"}, ["Ayala — Medium"]),
        ({"q": "zzz"}, []),
    ],
)
def test_search_and_filter_products(stocked, params, expected):
    assert _names(stocked, **params) == expected


def test_filter_by_species_and_paginate(stocked, catalog):
    assert _names(stocked, species=catalog["ayala"]) == ["Ayala — Medium", "Ayala — Large"]
    page = _list(stocked, limit=4)
    assert len(page["products"]) == 4 and page["has_more"] is True
    rest = _list(stocked, limit=4, offset=4)
    assert len(rest["products"]) == 2 and rest["has_more"] is False
    assert code(stocked.get(f"{PRODUCTS}?status=deleted")) == "VALIDATION_FAILED"
    assert code(stocked.get(f"{PRODUCTS}?limit=0")) == "VALIDATION_FAILED"
