"""Platform categories and species master: super admin only, bilingual search (M04/M05)."""

from urllib.parse import urlencode

import pytest
import sqlalchemy as sa

from app.extensions import db
from tests.catalog_helpers import (
    ADMIN,
    create_category,
    create_species,
    seed_catalog,
    species_body,
    upload_species_image,
)
from tests.helpers import code, customer_payload
from tests.stall_helpers import admin_client, image_bytes, verified_owner

pytestmark = pytest.mark.db

PUBLIC = "/api/v1/catalog"


@pytest.fixture
def admin(db_app, make_api):
    return admin_client(db_app, make_api)


@pytest.fixture
def catalog(admin):
    return seed_catalog(admin)


def _search(client, **params):
    query = urlencode(params)
    response = client.get(f"{PUBLIC}/species?{query}")
    assert response.status_code == 200, response.get_json()
    return [s["name"]["en"] for s in response.get_json()["species"]]


# ---------------------------------------------------------------- categories


def test_admin_adds_edits_and_deactivates_categories(admin, make_api, db_app):
    created = create_category(admin, "SEA_FISH", "Sea fish", "കടൽ മീൻ", 1)
    assert created == {
        "code": "SEA_FISH",
        "name": {"en": "Sea fish", "ml": "കടൽ മീൻ"},
        "sort_order": 1,
        "is_active": True,
    }
    create_category(admin, "DRIED_FISH", "Dried fish", "ഉണക്കമീൻ", 2)

    edited = admin.request(
        "PATCH", f"{ADMIN}/categories/SEA_FISH", json={"name_en": "Sea Fish", "sort_order": 5}
    )
    assert edited.status_code == 200
    assert edited.get_json()["category"]["name"] == {"en": "Sea Fish", "ml": "കടൽ മീൻ"}

    off = admin.post(f"{ADMIN}/categories/DRIED_FISH/deactivate")
    assert off.get_json()["category"]["is_active"] is False

    public = make_api().get(f"{PUBLIC}/categories").get_json()["categories"]
    assert [c["code"] for c in public] == ["SEA_FISH"]
    everything = admin.get(f"{ADMIN}/categories").get_json()["categories"]
    assert {c["code"]: c["is_active"] for c in everything} == {
        "DRIED_FISH": False,
        "SEA_FISH": True,
    }
    assert admin.post(f"{ADMIN}/categories/DRIED_FISH/activate").get_json()["category"]["is_active"]

    with db_app.app_context():
        actions = set(
            db.session.execute(
                sa.text("SELECT action FROM audit_logs WHERE entity_type = 'category'")
            ).scalars()
        )
    assert {
        "catalog.category_created",
        "catalog.category_updated",
        "catalog.category_deactivated",
        "catalog.category_activated",
    } <= actions


def test_category_validation_and_conflicts(admin):
    create_category(admin, "SEA_FISH", "Sea fish", "കടൽ മീൻ")
    dup = admin.post(
        f"{ADMIN}/categories", {"code": "SEA_FISH", "name_en": "Again", "name_ml": "വീണ്ടും"}
    )
    assert dup.status_code == 409 and code(dup) == "CATEGORY_EXISTS"
    wrong = admin.post(
        f"{ADMIN}/categories", {"code": "PRAWNS", "name_en": "Prawns", "name_ml": "Prawns"}
    )
    assert code(wrong) == "VALIDATION_FAILED"
    assert "name_ml" in wrong.get_json()["error"]["details"]["fields"]
    missing = admin.request("PATCH", f"{ADMIN}/categories/NOPE", json={"sort_order": 1})
    assert missing.status_code == 404 and code(missing) == "CATEGORY_NOT_FOUND"
    renamed = admin.request("PATCH", f"{ADMIN}/categories/SEA_FISH", json={"code": "X"})
    assert code(renamed) == "VALIDATION_FAILED"  # the code is the stable identifier


def test_only_super_admins_manage_master_data(api, db_app, make_api, catalog):
    verified_owner(api, db_app, 1)
    customer = make_api()
    customer.post("/api/v1/auth/register/customer", customer_payload())
    anonymous = make_api()
    body = {"code": "OTHERS", "name_en": "Others", "name_ml": "മറ്റുള്ളവ"}
    species_id = catalog["ayala"]
    for client, status in ((api, 403), (customer, 403), (anonymous, 401)):
        for response in (
            client.post(f"{ADMIN}/categories", body),
            client.request("PATCH", f"{ADMIN}/categories/SEA_FISH", json={"sort_order": 9}),
            client.post(f"{ADMIN}/categories/SEA_FISH/deactivate"),
            client.post(f"{ADMIN}/species", species_body("ayala", name_en="Fake")),
            client.request("PATCH", f"{ADMIN}/species/{species_id}", json={"name_en": "X"}),
            client.post(f"{ADMIN}/species/{species_id}/deactivate"),
            client.get(f"{ADMIN}/species"),
        ):
            assert response.status_code == status, response.get_json()
    assert _search(make_api(), q="ayala") == ["Ayala"]


# ---------------------------------------------------------------- species


def test_species_master_holds_bilingual_names_and_aliases(admin, catalog):
    response = admin.get(f"{ADMIN}/species/{catalog['mathi']}")
    species = response.get_json()["species"]
    assert species["name"] == {"en": "Mathi", "ml": "മത്തി"}
    assert species["category"]["code"] == "SEA_FISH"
    assert species["category"]["name"]["ml"] == "കടൽ മീൻ"
    assert species["aliases"] == ["Chaala", "ചാള", "Sardine", "Oil sardine"]
    assert species["scientific_name"] == "Sardinella longiceps"
    assert species["description"]["en"] == "Mathi, a Kerala favourite."
    assert species["default_sale_unit"] == "KG"


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("ayala", ["Ayala"]),
        ("അയല", ["Ayala"]),  # AC-M04-1
        ("mackerel", ["Ayala"]),  # word prefix of "Indian mackerel"
        ("Chaala", ["Mathi"]),  # AC-M05-2: alias
        ("ചാള", ["Mathi"]),
        ("SARD", ["Mathi"]),  # case-insensitive prefix
        ("ചെമ്മീന്‍", ["Chemmeen"]),  # old-style chillu spelling
        ("seer", ["Neymeen"]),
        ("king", ["Neymeen"]),
        ("tuna", ["Choora"]),
        ("pearl", ["Karimeen"]),
        ("crab", ["Njandu"]),
        ("xyz", []),
        ("%", []),
    ],
)
def test_bilingual_species_search(make_api, catalog, q, expected):
    assert _search(make_api(), q=q) == expected


def test_species_search_filters_by_category_and_paginates(make_api, catalog):
    client = make_api()
    assert _search(client, category="SEA_FISH") == ["Ayala", "Choora", "Mathi", "Neymeen"]
    page = client.get(f"{PUBLIC}/species?category=SEA_FISH&limit=3").get_json()
    assert len(page["species"]) == 3 and page["has_more"] is True
    rest = client.get(f"{PUBLIC}/species?category=SEA_FISH&limit=3&offset=3").get_json()
    assert [s["name"]["en"] for s in rest["species"]] == ["Neymeen"]
    assert rest["has_more"] is False
    bad = client.get(f"{PUBLIC}/species?limit=500")
    assert code(bad) == "VALIDATION_FAILED"


def test_admin_edits_species_names_and_aliases(admin, make_api, catalog):
    sid = catalog["ayala"]
    response = admin.request(
        "PATCH",
        f"{ADMIN}/species/{sid}",
        json={"name_ml": "അയില", "aliases": ["Aiyla", "അയല"], "seasonality_note": "All year"},
    )
    assert response.status_code == 200, response.get_json()
    species = response.get_json()["species"]
    assert species["name"]["ml"] == "അയില"
    assert species["aliases"] == ["Aiyla", "അയല"]
    assert species["seasonality_note"] == "All year"
    client = make_api()
    assert _search(client, q="aiyla") == ["Ayala"]
    assert _search(client, q="mackerel") == []  # old alias removed
    assert _search(client, q="അയില") == ["Ayala"]


def test_species_name_must_be_unique_and_category_must_exist(admin, catalog):
    dup = admin.post(f"{ADMIN}/species", species_body("ayala", name_en=" AYALA "))
    assert dup.status_code == 409 and code(dup) == "SPECIES_EXISTS"
    rename = admin.request(
        "PATCH", f"{ADMIN}/species/{catalog['mathi']}", json={"name_en": "Ayala"}
    )
    assert code(rename) == "SPECIES_EXISTS"
    unknown = admin.post(
        f"{ADMIN}/species", species_body("ayala", name_en="Avoli", category="NOPE")
    )
    assert unknown.status_code == 404 and code(unknown) == "CATEGORY_NOT_FOUND"
    missing = admin.get(f"{ADMIN}/species/01JBZ3M5Q8W4E2R6T7Y9V0A1BP")
    assert missing.status_code == 404 and code(missing) == "SPECIES_NOT_FOUND"
    wrong_script = admin.post(
        f"{ADMIN}/species", species_body("ayala", name_en="Avoli", name_ml="Avoli")
    )
    assert code(wrong_script) == "VALIDATION_FAILED"


def test_deactivated_species_and_categories_disappear_from_search(admin, make_api, catalog):
    client = make_api()
    admin.post(f"{ADMIN}/species/{catalog['choora']}/deactivate")
    assert _search(client, q="tuna") == []
    hidden = admin.get(f"{ADMIN}/species?q=tuna&include_inactive=true").get_json()["species"]
    assert [(s["name"]["en"], s["is_active"]) for s in hidden] == [("Choora", False)]

    admin.post(f"{ADMIN}/categories/CRAB/deactivate")
    assert _search(client, q="crab") == []
    blocked = admin.post(f"{ADMIN}/species", species_body("njandu", name_en="Lobster"))
    assert blocked.status_code == 422 and code(blocked) == "CATEGORY_INACTIVE"

    admin.post(f"{ADMIN}/categories/CRAB/activate")
    admin.post(f"{ADMIN}/species/{catalog['choora']}/activate")
    assert _search(client, q="crab") == ["Njandu"]
    assert _search(client, q="tuna") == ["Choora"]


def test_species_image_is_public_and_replaced(admin, make_api, catalog, db_app):
    sid = catalog["karimeen"]
    first = upload_species_image(admin, sid, image_bytes("PNG"))
    assert first.status_code == 200, first.get_json()
    url = first.get_json()["species"]["image_url"]
    served = make_api().get(url)
    assert served.status_code == 200
    assert served.headers["Content-Type"] == "image/webp"
    assert served.headers["Cache-Control"].startswith("public")
    served.close()

    second = upload_species_image(admin, sid, image_bytes())
    new_url = second.get_json()["species"]["image_url"]
    assert new_url != url
    assert make_api().get(url).status_code == 404  # old image removed
    with db_app.app_context():
        platform_media = db.session.execute(
            sa.text("SELECT COUNT(*) FROM media WHERE tenant_id IS NULL")
        ).scalar_one()
    assert platform_media == 1

    bad = upload_species_image(admin, sid, b"not an image")
    assert code(bad) == "UPLOAD_INVALID"


def test_nothing_is_hardcoded_the_catalogue_starts_empty(make_api):
    client = make_api()
    assert client.get(f"{PUBLIC}/categories").get_json()["categories"] == []
    assert client.get(f"{PUBLIC}/species").get_json() == {"species": [], "has_more": False}


def test_created_species_reports_creation_in_the_audit_log(admin, db_app):
    create_category(admin, "SEA_FISH", "Sea fish", "കടൽ മീൻ")
    species = create_species(admin, "ayala")
    with db_app.app_context():
        row = db.session.execute(
            sa.text(
                "SELECT actor_role, after_data FROM audit_logs "
                "WHERE action = 'catalog.species_created' AND entity_public_id = :p"
            ),
            {"p": species["id"]},
        ).one()
    assert row[0] == "SUPER_ADMIN"
    assert "Indian mackerel" in str(row[1])
