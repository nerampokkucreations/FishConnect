"""Helpers for catalog tests. The catalogue is test data entered through the admin API -
nothing here is seeded by the application."""

from __future__ import annotations

import io

from tests.helpers import Api
from tests.stall_helpers import KOLLAM, profile_payload, verified_owner

ADMIN = "/api/v1/admin/catalog"
PRODUCTS = "/api/v1/stall/products"

CATEGORIES = [
    ("SEA_FISH", "Sea fish", "കടൽ മീൻ", 1),
    ("BACKWATER_FISH", "Backwater fish", "കായൽ മീൻ", 2),
    ("PRAWNS", "Prawns & Shrimp", "ചെമ്മീൻ", 3),
    ("CRAB", "Crab & Lobster", "ഞണ്ട്", 4),
]

# key: (category, name_en, name_ml, scientific name, default unit, aliases)
SPECIES = {
    "mathi": (
        "SEA_FISH",
        "Mathi",
        "മത്തി",
        "Sardinella longiceps",
        "KG",
        ["Chaala", "ചാള", "Sardine", "Oil sardine"],
    ),
    "ayala": (
        "SEA_FISH",
        "Ayala",
        "അയല",
        "Rastrelliger kanagurta",
        "KG",
        ["Indian mackerel", "Mackerel"],
    ),
    "neymeen": (
        "SEA_FISH",
        "Neymeen",
        "നെയ്മീൻ",
        "Scomberomorus commerson",
        "KG",
        ["Seer fish", "King fish", "Vanjiram"],
    ),
    "choora": ("SEA_FISH", "Choora", "ചൂര", "Euthynnus affinis", "KG", ["Tuna"]),
    "chemmeen": ("PRAWNS", "Chemmeen", "ചെമ്മീൻ", None, "KG", ["Prawn", "Shrimp"]),
    "karimeen": (
        "BACKWATER_FISH",
        "Karimeen",
        "കരിമീൻ",
        "Etroplus suratensis",
        "PIECE_WEIGHED",
        ["Pearl spot"],
    ),
    "njandu": ("CRAB", "Njandu", "ഞണ്ട്", "Scylla serrata", "KG", ["Crab", "Mud crab"]),
}


def create_category(admin: Api, code: str, en: str, ml: str, sort_order: int = 0) -> dict:
    response = admin.post(
        f"{ADMIN}/categories",
        {"code": code, "name_en": en, "name_ml": ml, "sort_order": sort_order},
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["category"]


def species_body(key: str, **overrides) -> dict:
    category, en, ml, scientific, unit, aliases = SPECIES[key]
    body = {
        "category": category,
        "name_en": en,
        "name_ml": ml,
        "scientific_name": scientific,
        "default_sale_unit": unit,
        "aliases": aliases,
        "description_en": f"{en}, a Kerala favourite.",
    }
    body.update(overrides)
    return body


def create_species(admin: Api, key: str, **overrides) -> dict:
    response = admin.post(f"{ADMIN}/species", species_body(key, **overrides))
    assert response.status_code == 201, response.get_json()
    return response.get_json()["species"]


def seed_catalog(admin: Api) -> dict[str, str]:
    """Create the example categories and species; returns species key -> public id."""
    for code, en, ml, order in CATEGORIES:
        create_category(admin, code, en, ml, order)
    return {key: create_species(admin, key)["id"] for key in SPECIES}


def owner_with_stall(api: Api, app, n: int = 1) -> Api:
    """Registered, email-verified owner with a (draft) stall. Catalog setup is allowed
    before approval (BR-M01-4)."""
    verified_owner(api, app, n)
    overrides = {}
    if n == 2:
        overrides = {
            "legal_name": "Kollam Fish Co",
            "display_name_en": "Kollam Catch",
            "locality": "Chinnakada",
            "district_code": "KLM",
            "pincode": "691001",
            "latitude": KOLLAM[0],
            "longitude": KOLLAM[1],
            "contact_phone": "9847200002",
            "whatsapp_phone": None,
        }
    response = api.post("/api/v1/stall/profile", profile_payload(**overrides))
    assert response.status_code == 201, response.get_json()
    return api


def create_product(api: Api, species_id: str, **fields) -> dict:
    response = api.post(PRODUCTS, {"species": species_id, **fields})
    assert response.status_code == 201, response.get_json()
    return response.get_json()["product"]


def upload_product_photo(api: Api, product_id: str, data: bytes):
    headers = {"X-CSRF-Token": api.csrf} if api.csrf else {}
    return api.client.post(
        f"{PRODUCTS}/{product_id}/photos",
        data={"file": (io.BytesIO(data), "fish.jpg")},
        content_type="multipart/form-data",
        headers=headers,
    )


def upload_species_image(api: Api, species_id: str, data: bytes):
    headers = {"X-CSRF-Token": api.csrf} if api.csrf else {}
    return api.client.put(
        f"{ADMIN}/species/{species_id}/image",
        data={"file": (io.BytesIO(data), "fish.png")},
        content_type="multipart/form-data",
        headers=headers,
    )
