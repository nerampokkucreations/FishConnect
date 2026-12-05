"""Helpers for stall onboarding tests."""

from __future__ import annotations

import io

from PIL import Image

from app.core import totp
from tests.helpers import Api, last_email_token, make_super_admin, register_owner

# Marine Drive, Kochi (Ernakulam)
KOCHI = (9.9816, 76.2999)
# Kollam town
KOLLAM = (8.8932, 76.6141)

SESSIONS_ALL_DAY = [
    {"day_of_week": d, "opens_at": "00:00", "closes_at": "23:59"} for d in range(1, 8)
]


def profile_payload(**overrides) -> dict:
    data = {
        "legal_name": "Kochi Fresh Fish Traders",
        "display_name_en": "Kochi Fresh Fish",
        "display_name_ml": "കൊച്ചി ഫ്രഷ് ഫിഷ്",
        "description_en": "Fresh catch from Fort Kochi harbour every morning.",
        "contact_phone": "9847200001",
        "whatsapp_phone": "9847200001",
        "address_line1": "12/345 Market Road",
        "landmark": "Near Broadway",
        "locality": "Ernakulam South",
        "district_code": "EKM",
        "pincode": "682011",
        "latitude": KOCHI[0],
        "longitude": KOCHI[1],
        "fssai_number": "11223344556677",
    }
    data.update(overrides)
    return data


def image_bytes(fmt: str = "JPEG", size=(800, 600), *, exif: bool = True) -> bytes:
    mode = "RGBA" if fmt == "PNG" else "RGB"
    image = Image.new(mode, size, (20, 120, 200, 128) if mode == "RGBA" else (20, 120, 200))
    out = io.BytesIO()
    kwargs = {}
    if exif and fmt == "JPEG":
        tags = Image.Exif()
        tags[0x010F] = "SecretPhoneMaker"  # Make
        tags[0x8825] = {2: (9.0, 58.0, 54.0), 1: "N"}  # GPS IFD
        kwargs["exif"] = tags.tobytes()
    image.save(out, format=fmt, **kwargs)
    return out.getvalue()


def upload(api: Api, data: bytes, kind: str = "gallery", filename: str = "photo.jpg"):
    headers = {"X-CSRF-Token": api.csrf} if api.csrf else {}
    return api.client.post(
        "/api/v1/stall/photos",
        data={"kind": kind, "file": (io.BytesIO(data), filename)},
        content_type="multipart/form-data",
        headers=headers,
    )


def verified_owner(api: Api, app, n: int = 1) -> dict:
    """Register owner #n and verify their email; returns the user JSON."""
    user = register_owner(api, n)
    token = last_email_token(app, "auth.verify_email")
    assert api.post("/api/v1/auth/email/verify", {"token": token}).status_code == 204
    api.tenant_id = user["memberships"][0]["tenant_id"]
    return user


def build_ready_stall(api: Api, **profile) -> dict:
    """Create a stall with everything needed for submission (including one active product);
    returns the overview."""
    response = api.post("/api/v1/stall/profile", profile_payload(**profile))
    assert response.status_code == 201, response.get_json()
    assert upload(api, image_bytes(), kind="cover").status_code == 201
    assert api.put("/api/v1/stall/hours", {"sessions": SESSIONS_ALL_DAY}).status_code == 200
    response = api.put(
        "/api/v1/stall/fulfilment",
        {
            "pickup_enabled": True,
            "delivery_enabled": True,
            "delivery_radius_m": 3000,
            "min_order_delivery": "200.00",
            "free_delivery_threshold": "1000.00",
            "fee_bands": [
                {"from_m": 0, "to_m": 2000, "fee": "20.00"},
                {"from_m": 2000, "to_m": 3000, "fee": "40.00"},
            ],
        },
    )
    assert response.status_code == 200, response.get_json()
    add_test_product(api)
    return api.get("/api/v1/stall/profile").get_json()


def fixture_species_id(app) -> str:
    """A species for stall tests (BR-M01-5 needs one active product). Inserted directly:
    master data is test fixture data here, not the subject of the test."""
    from sqlalchemy import select

    from app.extensions import db
    from app.modules.catalog.models import (
        Category,
        CategoryTranslation,
        FishSpecies,
        FishSpeciesTranslation,
    )

    with app.app_context():
        existing = db.session.execute(select(FishSpecies.public_id)).scalars().first()
        if existing:
            return existing
        category = Category(code="TEST_FISH", sort_order=0)
        db.session.add(category)
        db.session.flush()
        db.session.add(CategoryTranslation(category_id=category.id, locale="en", name="Fish"))
        species = FishSpecies(category_id=category.id, default_sale_unit="KG")
        db.session.add(species)
        db.session.flush()
        for locale, name in (("en", "Ayala"), ("ml", "അയല")):
            db.session.add(FishSpeciesTranslation(species_id=species.id, locale=locale, name=name))
        db.session.commit()
        return species.public_id


def add_test_product(api: Api) -> dict:
    species = fixture_species_id(api.client.application)
    response = api.post("/api/v1/stall/products", {"species": species, "size_grade": "MEDIUM"})
    assert response.status_code == 201, response.get_json()
    return response.get_json()["product"]


def admin_client(app, make_api) -> Api:
    secret = make_super_admin(app)
    client = make_api()
    assert client.login("ops@fishconnect.example", totp_code=totp.totp(secret)).status_code == 200
    return client


def submit_and_approve(owner: Api, admin: Api) -> dict:
    assert owner.post("/api/v1/stall/submit").get_json()["tenant"]["status"] == "PENDING_APPROVAL"
    response = admin.post(f"/api/v1/admin/tenants/{owner.tenant_id}/approve", {"note": "Visited"})
    assert response.status_code == 200, response.get_json()
    return response.get_json()
