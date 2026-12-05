"""Tenant isolation for stall data, at the API and in the database (defense in depth)."""

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from tests.helpers import code, customer_payload, employee_session
from tests.stall_helpers import (
    KOLLAM,
    admin_client,
    build_ready_stall,
    image_bytes,
    profile_payload,
    upload,
    verified_owner,
)

pytestmark = pytest.mark.db

PROFILE = "/api/v1/stall/profile"


@pytest.fixture
def owner_a(api, db_app):
    verified_owner(api, db_app, 1)
    build_ready_stall(api)
    return api


@pytest.fixture
def owner_b(make_api, db_app):
    client = make_api()
    verified_owner(client, db_app, 2)
    build_ready_stall(
        client,
        legal_name="Kollam Fish Co",
        display_name_en="Kollam Catch",
        locality="Chinnakada",
        district_code="KLM",
        pincode="691001",
        latitude=KOLLAM[0],
        longitude=KOLLAM[1],
        contact_phone="9847200002",
        whatsapp_phone=None,
    )
    return client


def _profile(client) -> dict:
    return client.get(PROFILE).get_json()


def test_each_owner_only_sees_their_own_stall(owner_a, owner_b):
    a, b = _profile(owner_a), _profile(owner_b)
    assert a["stall"]["id"] != b["stall"]["id"]
    assert a["stall"]["display_name"]["en"] == "Kochi Fresh Fish"
    assert b["stall"]["display_name"]["en"] == "Kollam Catch"
    assert b["stall"]["code"] == "KLM001"


def test_tenant_header_cannot_reach_another_stall(owner_a, owner_b):
    foreign = {"X-Tenant-ID": owner_b.tenant_id}
    attempts = [
        owner_a.get(PROFILE, headers=foreign),
        owner_a.request("PATCH", PROFILE, json={"description_en": "hacked"}, headers=foreign),
        owner_a.put("/api/v1/stall/hours", {"sessions": []}, headers=foreign),
        owner_a.post("/api/v1/stall/submit", headers=foreign),
        owner_a.post("/api/v1/stall/status", {"status": "INACTIVE"}, headers=foreign),
    ]
    for response in attempts:
        assert response.status_code == 403 and code(response) == "NO_TENANT_ACCESS"
    assert _profile(owner_b)["stall"]["description"]["en"].startswith("Fresh catch")


def test_updates_only_touch_the_callers_stall(owner_a, owner_b):
    before_b = _profile(owner_b)["stall"]
    owner_a.request("PATCH", PROFILE, json={"description_en": "Only A changes"})
    owner_a.put(
        "/api/v1/stall/hours",
        {"sessions": [{"day_of_week": 1, "opens_at": "06:00", "closes_at": "07:00"}]},
    )
    owner_a.put(
        "/api/v1/stall/fulfilment",
        {"pickup_enabled": True, "delivery_enabled": False, "delivery_radius_m": 1000},
    )
    after_b = _profile(owner_b)["stall"]
    assert after_b["description"] == before_b["description"]
    assert after_b["hours"] == before_b["hours"] and len(after_b["hours"]) == 7
    assert after_b["fulfilment"] == before_b["fulfilment"]


def test_photos_of_another_tenant_cannot_be_deleted_or_viewed(owner_a, owner_b, make_api):
    b_cover = _profile(owner_b)["stall"]["photos"]["cover"]
    deleted = owner_a.request("DELETE", f"/api/v1/stall/photos/{b_cover['id']}")
    assert deleted.status_code == 404
    # B's stall is still a draft: its images are private to B's staff
    assert owner_a.get(b_cover["url"]).status_code == 404
    assert make_api().get(b_cover["url"]).status_code == 404
    own = owner_b.get(b_cover["url"])
    assert own.status_code == 200
    own.close()
    assert _profile(owner_b)["stall"]["photos"]["cover"]["id"] == b_cover["id"]


def test_employee_of_one_stall_cannot_reach_another(owner_a, owner_b, make_api):
    staff_a, _ = employee_session(make_api, owner_a, ["stall.profile.manage"])
    response = staff_a.get(PROFILE, headers={"X-Tenant-ID": owner_b.tenant_id})
    assert code(response) == "NO_TENANT_ACCESS"
    assert staff_a.get(PROFILE).get_json()["stall"]["display_name"]["en"] == "Kochi Fresh Fish"
    photo = _profile(owner_b)["stall"]["photos"]["cover"]
    assert staff_a.get(photo["url"]).status_code == 404


def test_customer_and_admin_cannot_use_stall_staff_apis(owner_a, make_api, db_app):
    customer = make_api()
    customer.post("/api/v1/auth/register/customer", customer_payload())
    admin = admin_client(db_app, make_api)
    for client in (customer, admin):
        for response in (
            client.get(PROFILE, headers={"X-Tenant-ID": owner_a.tenant_id}),
            client.request("PATCH", PROFILE, json={"description_en": "x"}),
            client.post("/api/v1/stall/submit"),
        ):
            assert response.status_code == 403 and code(response) == "NO_TENANT_ACCESS"


def test_unauthenticated_requests_are_rejected(make_api):
    anonymous = make_api()
    assert anonymous.get(PROFILE).status_code == 401
    assert anonymous.post(PROFILE, profile_payload()).status_code == 401
    assert anonymous.post("/api/v1/stall/submit").status_code == 401
    response = anonymous.client.post(
        "/api/v1/stall/photos",
        data={"kind": "cover"},
        content_type="multipart/form-data",
    )
    assert response.status_code == 401
    assert anonymous.get("/api/v1/admin/tenants").status_code == 401


# ---------------------------------------------------------------- database level


def _ids(app, sql):
    with app.app_context():
        return db.session.execute(sa.text(sql)).all()


@pytest.fixture
def two_stalls(owner_a, owner_b, db_app):
    rows = _ids(db_app, "SELECT tenant_id, id, cover_media_id FROM stalls ORDER BY id")
    return rows[0], rows[1]


@pytest.mark.parametrize(
    "statement",
    [
        # hours row claiming tenant A but pointing at stall B
        "INSERT INTO stall_hours (tenant_id, stall_id, day_of_week, opens_at, closes_at) "
        "VALUES (:ta, :sb, 1, '06:00', '07:00')",
        "INSERT INTO delivery_fee_bands (tenant_id, stall_id, from_m, to_m, fee) "
        "VALUES (:ta, :sb, 0, 1000, 10)",
        # gallery photo of stall A using tenant B's image
        "INSERT INTO stall_photos (tenant_id, stall_id, media_id) VALUES (:ta, :sa, :mb)",
        # stall A using tenant B's image as cover
        "UPDATE stalls SET cover_media_id = :mb WHERE id = :sa",
    ],
)
def test_database_rejects_cross_tenant_links(db_app, two_stalls, statement):
    (ta, sa_id, _), (_, sb, mb) = two_stalls
    with db_app.app_context(), pytest.raises(IntegrityError):
        db.session.execute(sa.text(statement), {"ta": ta, "sa": sa_id, "sb": sb, "mb": mb})
    with db_app.app_context():
        db.session.rollback()


def test_same_tenant_links_are_accepted(db_app, two_stalls):
    (ta, sa_id, _), _ = two_stalls
    with db_app.app_context():
        db.session.execute(
            sa.text(
                "INSERT INTO stall_hours (tenant_id, stall_id, day_of_week, opens_at, closes_at) "
                "VALUES (:ta, :sa, 2, '06:00', '07:00')"
            ),
            {"ta": ta, "sa": sa_id},
        )
        db.session.rollback()


def test_photo_upload_uses_server_side_tenant(owner_a, db_app):
    response = upload(owner_a, image_bytes())
    media_id = response.get_json()["photo"]["id"]
    with db_app.app_context():
        same = db.session.execute(
            sa.text(
                "SELECT m.tenant_id = s.tenant_id FROM media m "
                "JOIN stalls s ON s.id = (SELECT MIN(id) FROM stalls) WHERE m.public_id = :m"
            ),
            {"m": media_id},
        ).scalar_one()
    assert same == 1
