"""Public marketplace search: only approved, active stalls; no private data."""

import pytest

from tests.helpers import code
from tests.stall_helpers import (
    KOCHI,
    KOLLAM,
    admin_client,
    build_ready_stall,
    submit_and_approve,
    verified_owner,
)

pytestmark = pytest.mark.db

KOLLAM_PROFILE = {
    "legal_name": "Kollam Fish Co",
    "display_name_en": "Kollam Catch",
    "display_name_ml": "കൊല്ലം മീൻ",
    "locality": "Chinnakada",
    "district_code": "KLM",
    "pincode": "691001",
    "latitude": KOLLAM[0],
    "longitude": KOLLAM[1],
    "contact_phone": "9847200002",
}


@pytest.fixture
def marketplace(api, make_api, db_app):
    """Kochi and Kollam stalls approved; a third business left as a draft."""
    admin = admin_client(db_app, make_api)
    verified_owner(api, db_app, 1)
    build_ready_stall(api)
    submit_and_approve(api, admin)
    kollam = make_api()
    verified_owner(kollam, db_app, 2)
    build_ready_stall(kollam, **KOLLAM_PROFILE)
    submit_and_approve(kollam, admin)
    draft = make_api()
    verified_owner(draft, db_app, 3)
    build_ready_stall(draft, display_name_en="Draft Fish Stall", contact_phone="9847200003")
    return {"kochi": api, "kollam": kollam, "draft": draft, "admin": admin}


def _search(client, query=""):
    response = client.get(f"/api/v1/stalls{query}")
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def _names(result):
    return [s["display_name"]["en"] for s in result["stalls"]]


def test_only_approved_active_stalls_are_listed(marketplace, make_api):
    result = _search(make_api())
    assert sorted(_names(result)) == ["Kochi Fresh Fish", "Kollam Catch"]
    card = result["stalls"][0]
    assert set(card) == {
        "id",
        "slug",
        "display_name",
        "locality",
        "district",
        "cover_url",
        "pickup_enabled",
        "delivery_enabled",
        "is_open_now",
    }
    draft_slug = marketplace["draft"].get("/api/v1/stall/profile").get_json()["stall"]["slug"]
    assert make_api().get(f"/api/v1/stalls/{draft_slug}").status_code == 404


def test_search_by_district_and_text(marketplace, make_api):
    client = make_api()
    assert _names(_search(client, "?district=KLM")) == ["Kollam Catch"]
    assert _names(_search(client, "?district=TVM")) == []
    assert _names(_search(client, "?q=kochi")) == ["Kochi Fresh Fish"]
    assert _names(_search(client, "?q=മീൻ")) == ["Kollam Catch"]  # Malayalam name
    assert _names(_search(client, "?q=Chinnakada")) == ["Kollam Catch"]  # locality
    assert _names(_search(client, "?q=%25%25")) == []  # LIKE wildcards are escaped


def test_nearby_search_sorts_by_distance_and_reports_delivery(marketplace, make_api, db_app):
    kaloor = make_api()  # a third approved stall about 2.2 km north of the Kochi one
    verified_owner(kaloor, db_app, 4)
    build_ready_stall(
        kaloor,
        display_name_en="Kaloor Meen Kada",
        locality="Kaloor",
        latitude=KOCHI[0] + 0.02,
        longitude=KOCHI[1],
        contact_phone="9847200004",
    )
    submit_and_approve(kaloor, marketplace["admin"])

    client = make_api()
    result = _search(client, f"?latitude={KOCHI[0] + 0.005}&longitude={KOCHI[1]}&radius_km=50")
    assert _names(result) == ["Kochi Fresh Fish", "Kaloor Meen Kada"]  # nearest first
    kochi, kaloor_card = result["stalls"]
    assert 500 < kochi["distance_m"] < 600  # 0.005 degree of latitude ~ 0.55 km
    assert 1600 < kaloor_card["distance_m"] < 1800
    assert kochi["delivers_to_you"] is True  # within its 3 km radius

    far = _search(client, f"?latitude={KOLLAM[0] + 0.3}&longitude={KOLLAM[1]}&radius_km=50")
    assert _names(far) == ["Kollam Catch"]
    assert far["stalls"][0]["distance_m"] > 30_000
    assert far["stalls"][0]["delivers_to_you"] is False  # outside the 3 km radius
    within_1km = _search(client, f"?latitude={KOCHI[0]}&longitude={KOCHI[1]}&radius_km=1")
    assert _names(within_1km) == ["Kochi Fresh Fish"]


def test_pagination(marketplace, make_api):
    client = make_api()
    first = _search(client, "?limit=1")
    second = _search(client, "?limit=1&offset=1")
    assert first["has_more"] is True and second["has_more"] is False
    assert _names(first) != _names(second)


@pytest.mark.parametrize(
    "query",
    [
        "?latitude=9.98",  # longitude missing
        "?radius_km=500",
        "?limit=500",
        "?district=ekm' OR 1=1",
        "?q=a",
        "?tenant_id=1",  # unknown parameters are rejected
    ],
)
def test_search_parameters_are_validated(marketplace, make_api, query):
    response = make_api().get(f"/api/v1/stalls{query}")
    assert response.status_code == 400 and code(response) == "VALIDATION_FAILED"


def test_public_detail_hides_private_fields(marketplace, make_api):
    slug = marketplace["kochi"].get("/api/v1/stall/profile").get_json()["stall"]["slug"]
    stall = make_api().get(f"/api/v1/stalls/{slug}").get_json()["stall"]
    for private in ("code", "status", "gstin", "created_at", "tenant_id", "legal_name"):
        assert private not in stall
    assert stall["fulfilment"]["fee_bands"][0] == {"from_m": 0, "to_m": 2000, "fee": "20.00"}
    assert stall["address"]["district"]["code"] == "EKM"
    assert make_api().get("/api/v1/stalls/no-such-stall").status_code == 404


def test_hidden_stalls_disappear_from_search(marketplace, make_api):
    client = make_api()
    marketplace["kollam"].post("/api/v1/stall/status", {"status": "INACTIVE"})
    assert _names(_search(client)) == ["Kochi Fresh Fish"]
    admin, kochi = marketplace["admin"], marketplace["kochi"]
    admin.post(
        f"/api/v1/admin/tenants/{kochi.tenant_id}/suspend",
        {"reason_code": "CUSTOMER_COMPLAINTS", "note": "Under review."},
    )
    assert _names(_search(client)) == []


def test_districts_reference_list(make_api, migrated_db, db_app):
    districts = make_api().get("/api/v1/districts").get_json()["districts"]
    assert len(districts) == 14
    assert {"code": "EKM", "name_en": "Ernakulam", "name_ml": "എറണാകുളം"} in districts
