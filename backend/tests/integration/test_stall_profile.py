"""Stall registration, profile, hours, fulfilment, photos and staff permissions (M01/M02)."""

import io

import pytest
from PIL import Image
from sqlalchemy import select

from app.extensions import db
from app.modules.platform.models import AuditLog
from tests.helpers import code, customer_payload, employee_session
from tests.stall_helpers import (
    SESSIONS_ALL_DAY,
    build_ready_stall,
    image_bytes,
    profile_payload,
    upload,
    verified_owner,
)

pytestmark = pytest.mark.db

PROFILE = "/api/v1/stall/profile"


@pytest.fixture
def owner(api, db_app):
    verified_owner(api, db_app)
    return api


def _fields(response) -> dict:
    return response.get_json()["error"]["details"]["fields"]


def test_owner_registers_stall_as_hidden_draft(owner, make_api):
    response = owner.post(PROFILE, profile_payload())
    assert response.status_code == 201
    body = response.get_json()
    stall = body["stall"]
    assert body["tenant"]["status"] == "DRAFT" and stall["status"] == "DRAFT"
    assert body["tenant"]["legal_name"] == "Kochi Fresh Fish Traders"
    assert stall["code"] == "EKM001" and stall["slug"] == "kochi-fresh-fish-ernakulam-south"
    assert stall["display_name"] == {"en": "Kochi Fresh Fish", "ml": "കൊച്ചി ഫ്രഷ് ഫിഷ്"}
    assert stall["address"]["district"]["name_ml"] == "എറണാകുളം"
    assert stall["contact_phone"] == "+919847200001"
    assert stall["location"] == {"latitude": 9.9816, "longitude": 76.2999}
    assert body["is_public"] is False
    pending = {i["key"] for i in body["checklist"] if not i["done"]}
    assert pending == {"cover_photo", "opening_hours", "active_product"}
    # AC-M01-1: a draft is not visible anywhere in the marketplace
    anonymous = make_api()
    assert anonymous.get("/api/v1/stalls").get_json()["stalls"] == []
    assert anonymous.get(f"/api/v1/stalls/{stall['slug']}").status_code == 404


def test_one_stall_per_business(owner):
    assert owner.post(PROFILE, profile_payload()).status_code == 201
    again = owner.post(PROFILE, profile_payload(display_name_en="Second"))
    assert again.status_code == 409 and code(again) == "STALL_EXISTS"


@pytest.mark.parametrize(
    ("overrides", "error_code", "field"),
    [
        ({"pincode": "560001"}, "LOCATION_OUT_OF_REGION", "pincode"),  # AC-M01-5
        ({"latitude": 12.9716, "longitude": 77.5946}, "LOCATION_OUT_OF_REGION", "latitude"),
        ({"district_code": "BLR"}, "VALIDATION_FAILED", "district_code"),
        ({"fssai_number": "12345"}, "VALIDATION_FAILED", "fssai_number"),
        ({"gstin": "32ABCDE1234F1Z"}, "VALIDATION_FAILED", "gstin"),
        ({"contact_phone": "12345"}, "VALIDATION_FAILED", "contact_phone"),
        ({"display_name_en": "A"}, "VALIDATION_FAILED", "display_name_en"),
        ({"latitude": 95}, "VALIDATION_FAILED", "latitude"),
    ],
)
def test_profile_validation(owner, overrides, error_code, field):
    response = owner.post(PROFILE, profile_payload(**overrides))
    assert response.status_code == 400
    assert code(response) == error_code
    assert field in _fields(response)


@pytest.mark.parametrize(
    "forged",
    [{"tenant_id": "01JABCDEFGHJKMNPQRSTVWXYZ0"}, {"status": "ACTIVE"}, {"code": "X1"}],
)
def test_client_cannot_set_tenant_status_or_code(owner, forged):
    response = owner.post(PROFILE, {**profile_payload(), **forged})
    assert response.status_code == 400 and code(response) == "VALIDATION_FAILED"


def test_html_is_stripped_from_text(owner):
    response = owner.post(
        PROFILE,
        profile_payload(
            display_name_en="<b>Kochi</b> Fish",
            description_en="Fresh <script>alert(1)</script>fish\n<i>daily</i>",
        ),
    )
    stall = response.get_json()["stall"]
    assert stall["display_name"]["en"] == "Kochi Fish"
    assert stall["description"]["en"] == "Fresh alert(1)fish\ndaily"


def test_profile_update_is_partial_and_audited(owner, db_app):
    owner.post(PROFILE, profile_payload())
    response = owner.request(
        "PATCH", PROFILE, json={"display_name_ml": "മത്സ്യം", "whatsapp_phone": None}
    )
    assert response.status_code == 200
    stall = response.get_json()["stall"]
    assert stall["display_name"]["ml"] == "മത്സ്യം" and stall["whatsapp_phone"] is None
    assert stall["display_name"]["en"] == "Kochi Fresh Fish"
    bad = owner.request("PATCH", PROFILE, json={"latitude": 9.9})
    assert bad.status_code == 400  # latitude and longitude go together
    with db_app.app_context():
        actions = set(db.session.execute(select(AuditLog.action)).scalars())
    assert {"stall.created", "stall.profile_updated"} <= actions


def test_profile_requires_a_stall_first(owner):
    response = owner.request("PATCH", PROFILE, json={"display_name_en": "X Fish"})
    assert response.status_code == 404 and code(response) == "STALL_NOT_FOUND"
    assert owner.get(PROFILE).get_json()["stall"] is None


# ---------------------------------------------------------------- hours


def test_opening_hours(owner):
    owner.post(PROFILE, profile_payload())
    sessions = [
        {"day_of_week": 1, "opens_at": "16:00", "closes_at": "20:00"},
        {"day_of_week": 1, "opens_at": "06:00", "closes_at": "12:00"},
        {"day_of_week": 7, "opens_at": "06:00", "closes_at": "11:00"},
    ]
    response = owner.put("/api/v1/stall/hours", {"sessions": sessions})
    assert response.status_code == 200
    assert response.get_json()["stall"]["hours"] == [
        {"day_of_week": 1, "opens_at": "06:00", "closes_at": "12:00"},
        {"day_of_week": 1, "opens_at": "16:00", "closes_at": "20:00"},
        {"day_of_week": 7, "opens_at": "06:00", "closes_at": "11:00"},
    ]
    overlap = owner.put(
        "/api/v1/stall/hours",
        {
            "sessions": [
                {"day_of_week": 2, "opens_at": "06:00", "closes_at": "12:00"},
                {"day_of_week": 2, "opens_at": "11:00", "closes_at": "14:00"},
            ]
        },
    )
    assert overlap.status_code == 400 and code(overlap) == "HOURS_OVERLAP"
    overnight = owner.put(
        "/api/v1/stall/hours",
        {"sessions": [{"day_of_week": 3, "opens_at": "22:00", "closes_at": "02:00"}]},
    )
    assert overnight.status_code == 400
    bad_day = owner.put(
        "/api/v1/stall/hours",
        {"sessions": [{"day_of_week": 8, "opens_at": "06:00", "closes_at": "08:00"}]},
    )
    assert bad_day.status_code == 400
    # failed saves change nothing
    assert len(owner.get(PROFILE).get_json()["stall"]["hours"]) == 3


# ---------------------------------------------------------------- fulfilment


def _fulfilment(**overrides):
    data = {
        "pickup_enabled": True,
        "delivery_enabled": True,
        "delivery_radius_m": 5000,
        "fee_bands": [
            {"from_m": 0, "to_m": 3000, "fee": "0.00"},
            {"from_m": 3000, "to_m": 5000, "fee": "30.00"},
        ],
    }
    data.update(overrides)
    return data


def test_fulfilment_settings(owner):
    owner.post(PROFILE, profile_payload())
    response = owner.put("/api/v1/stall/fulfilment", _fulfilment(min_order_delivery="150.5"))
    assert response.status_code == 200
    fulfilment = response.get_json()["stall"]["fulfilment"]
    assert fulfilment["delivery_radius_m"] == 5000
    assert fulfilment["min_order_delivery"] == "150.50"
    assert [b["fee"] for b in fulfilment["fee_bands"]] == ["0.00", "30.00"]

    gap = owner.put(
        "/api/v1/stall/fulfilment",
        _fulfilment(
            delivery_radius_m=6000,
            fee_bands=[
                {"from_m": 0, "to_m": 3000, "fee": "20.00"},
                {"from_m": 4000, "to_m": 6000, "fee": "40.00"},
            ],
        ),
    )
    assert gap.status_code == 400 and code(gap) == "FEE_BANDS_INVALID"  # AC-M02-4
    too_far = owner.put("/api/v1/stall/fulfilment", _fulfilment(delivery_radius_m=12000))
    assert code(too_far) == "VALUE_EXCEEDS_PLATFORM_LIMIT"
    negative = owner.put("/api/v1/stall/fulfilment", _fulfilment(min_order_pickup="-1"))
    assert negative.status_code == 400
    pickup_only = owner.put(
        "/api/v1/stall/fulfilment", _fulfilment(delivery_enabled=False, fee_bands=[])
    )
    assert pickup_only.status_code == 200
    assert pickup_only.get_json()["stall"]["fulfilment"]["fee_bands"] == []


# ---------------------------------------------------------------- photos


def test_cover_and_gallery_photos(owner, db_app):
    owner.post(PROFILE, profile_payload())
    cover = upload(owner, image_bytes(), kind="cover")
    assert cover.status_code == 201
    photo = cover.get_json()["photo"]
    served = owner.get(photo["url"])
    assert served.status_code == 200 and served.mimetype == "image/webp"
    assert served.headers["Cache-Control"] == "private, no-store"  # draft: staff only
    assert b"SecretPhoneMaker" not in served.data  # EXIF removed
    with Image.open(io.BytesIO(served.data)) as image:
        assert image.format == "WEBP"
    served.close()

    # replacing the cover removes the old image
    new_cover = upload(owner, image_bytes("PNG"), kind="cover", filename="c.png")
    assert new_cover.status_code == 201
    assert owner.get(photo["url"]).status_code == 404

    for _ in range(6):
        assert upload(owner, image_bytes()).status_code == 201
    full = upload(owner, image_bytes())
    assert full.status_code == 422 and code(full) == "PHOTO_LIMIT_REACHED"
    photos = owner.get(PROFILE).get_json()["stall"]["photos"]
    assert photos["cover"]["id"] == new_cover.get_json()["photo"]["id"]
    assert len(photos["gallery"]) == 6

    first = photos["gallery"][0]["id"]
    assert owner.request("DELETE", f"/api/v1/stall/photos/{first}").status_code == 204
    assert len(owner.get(PROFILE).get_json()["stall"]["photos"]["gallery"]) == 5
    assert owner.request("DELETE", f"/api/v1/stall/photos/{first}").status_code == 404


def test_invalid_and_oversized_uploads(owner):
    owner.post(PROFILE, profile_payload())
    fake = upload(owner, b"#!/bin/sh\necho pwned", filename="photo.jpg")
    assert fake.status_code == 400 and code(fake) == "UPLOAD_INVALID"
    huge = upload(owner, b"\xff\xd8\xff" + b"0" * (6 * 1024 * 1024))
    assert huge.status_code == 413
    missing = owner.client.post(
        "/api/v1/stall/photos",
        data={"kind": "cover"},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": owner.csrf},
    )
    assert code(missing) == "UPLOAD_INVALID"
    assert owner.get(PROFILE).get_json()["stall"]["photos"] == {"cover": None, "gallery": []}


def test_upload_requires_csrf(owner):
    owner.post(PROFILE, profile_payload())
    response = owner.client.post(
        "/api/v1/stall/photos",
        data={"kind": "cover", "file": (io.BytesIO(image_bytes()), "a.jpg")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 403 and code(response) == "CSRF_FAILED"


# ---------------------------------------------------------------- permissions


def test_staff_permissions_on_stall_management(owner, make_api):
    build_ready_stall(owner)
    editor, _ = employee_session(make_api, owner, ["stall.profile.manage"])
    viewer, _ = employee_session(make_api, owner, ["orders.view"])

    assert viewer.get(PROFILE).status_code == 200  # any member can read the profile
    for client, expected in ((editor, 200), (viewer, 403)):
        patch = client.request("PATCH", PROFILE, json={"description_en": "Updated by staff"})
        assert patch.status_code == expected
        hours = client.put("/api/v1/stall/hours", {"sessions": SESSIONS_ALL_DAY})
        assert hours.status_code == expected
    # fulfilment needs stall.settings.manage; creating and submitting need the owner
    assert editor.put("/api/v1/stall/fulfilment", _fulfilment()).status_code == 403
    submit = editor.post("/api/v1/stall/submit")
    assert submit.status_code == 403 and code(submit) == "OWNER_ONLY"


def test_customers_cannot_manage_stalls(make_api):
    customer = make_api()
    customer.post("/api/v1/auth/register/customer", customer_payload())
    assert code(customer.post(PROFILE, profile_payload())) == "NO_TENANT_ACCESS"
    assert code(customer.get(PROFILE)) == "NO_TENANT_ACCESS"
    assert make_api().get(PROFILE).status_code == 401
