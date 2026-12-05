"""Only the owning stall and its authorised employees may see or manage its products - at the
API and in the database (defense in depth)."""

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from tests.catalog_helpers import (
    PRODUCTS,
    create_product,
    owner_with_stall,
    seed_catalog,
    upload_product_photo,
)
from tests.helpers import code, customer_payload, employee_session
from tests.stall_helpers import admin_client, image_bytes

pytestmark = pytest.mark.db

CATALOG = "catalog.manage"


@pytest.fixture
def admin(db_app, make_api):
    return admin_client(db_app, make_api)


@pytest.fixture
def catalog(admin):
    return seed_catalog(admin)


@pytest.fixture
def owner_a(api, db_app, catalog):
    return owner_with_stall(api, db_app, 1)


@pytest.fixture
def owner_b(make_api, db_app, catalog):
    return owner_with_stall(make_api(), db_app, 2)


@pytest.fixture
def product_b(owner_b, catalog):
    product = create_product(owner_b, catalog["karimeen"], approx_piece_weight_kg="0.250")
    response = upload_product_photo(owner_b, product["id"], image_bytes())
    assert response.status_code == 201
    return response.get_json()["product"]


def _write_attempts(client, product, catalog, headers=None):
    pid = product["id"]
    photo = product["photos"][0]["id"] if product["photos"] else "01JBZ3M5Q8W4E2R6T7Y9V0A1BP"
    kw = {"headers": headers} if headers else {}
    return [
        client.request("PATCH", f"{PRODUCTS}/{pid}", json={"show_online": False}, **kw),
        client.post(f"{PRODUCTS}/{pid}/deactivate", **kw),
        client.post(f"{PRODUCTS}/{pid}/activate", **kw),
        client.request("DELETE", f"{PRODUCTS}/{pid}/photos/{photo}", **kw),
    ]


def test_owners_only_see_their_own_products(owner_a, owner_b, product_b, catalog):
    create_product(owner_a, catalog["ayala"])
    a_list = owner_a.get(PRODUCTS).get_json()
    b_list = owner_b.get(PRODUCTS).get_json()
    assert [p["display_name"]["en"] for p in a_list["products"]] == ["Ayala"]
    assert [p["display_name"]["en"] for p in b_list["products"]] == ["Karimeen"]
    assert a_list["counts"] == {"active": 1, "inactive": 0}
    # Searching for B's species from A finds nothing of B's
    assert owner_a.get(f"{PRODUCTS}?q=karimeen").get_json()["products"] == []


def test_another_stall_cannot_read_or_change_a_product(owner_a, product_b, owner_b, catalog):
    assert owner_a.get(f"{PRODUCTS}/{product_b['id']}").status_code == 404
    for response in _write_attempts(owner_a, product_b, catalog):
        assert response.status_code == 404, response.get_json()
        assert code(response) == "PRODUCT_NOT_FOUND"
    upload = upload_product_photo(owner_a, product_b["id"], image_bytes())
    assert upload.status_code == 404
    after = owner_b.get(f"{PRODUCTS}/{product_b['id']}").get_json()["product"]
    assert after["show_online"] is True and after["is_active"] is True
    assert len(after["photos"]) == 1


def test_same_species_in_two_stalls_are_independent_products(owner_a, owner_b, catalog):
    """AC-M04-4 groundwork: two stalls may each sell 'Ayala — Medium'."""
    a = create_product(owner_a, catalog["ayala"], size_grade="MEDIUM")
    b = create_product(owner_b, catalog["ayala"], size_grade="MEDIUM")
    assert a["id"] != b["id"] and a["species"]["id"] == b["species"]["id"]
    owner_a.post(f"{PRODUCTS}/{a['id']}/deactivate")
    assert owner_b.get(f"{PRODUCTS}/{b['id']}").get_json()["product"]["is_active"] is True


def test_tenant_header_cannot_select_another_stall(owner_a, owner_b, product_b, catalog):
    foreign = {"X-Tenant-ID": owner_b.tenant_id}
    attempts = [
        owner_a.get(PRODUCTS, headers=foreign),
        owner_a.get(f"{PRODUCTS}/{product_b['id']}", headers=foreign),
        owner_a.post(PRODUCTS, {"species": catalog["ayala"]}, headers=foreign),
        *_write_attempts(owner_a, product_b, catalog, headers=foreign),
    ]
    for response in attempts:
        assert response.status_code == 403 and code(response) == "NO_TENANT_ACCESS"
    assert len(owner_b.get(PRODUCTS).get_json()["products"]) == 1


def test_client_cannot_choose_tenant_or_stall_in_the_body(owner_a, owner_b, catalog, db_app):
    with db_app.app_context():
        b_tenant, b_stall = db.session.execute(
            sa.text("SELECT tenant_id, id FROM stalls ORDER BY id DESC LIMIT 1")
        ).one()
    response = owner_a.post(
        PRODUCTS, {"species": catalog["ayala"], "tenant_id": b_tenant, "stall_id": b_stall}
    )
    assert code(response) == "VALIDATION_FAILED"
    assert owner_b.get(PRODUCTS).get_json()["products"] == []


def test_employee_needs_catalog_permission_to_manage(owner_a, make_api, catalog):
    product = create_product(owner_a, catalog["ayala"])
    viewer, _ = employee_session(make_api, owner_a, ["stock.view"])
    # Any active member may view the catalog
    assert viewer.get(PRODUCTS).status_code == 200
    assert viewer.get(f"{PRODUCTS}/{product['id']}").status_code == 200
    for response in (
        viewer.post(PRODUCTS, {"species": catalog["mathi"]}),
        *_write_attempts(viewer, product, catalog),
        upload_product_photo(viewer, product["id"], image_bytes()),
    ):
        assert response.status_code == 403 and code(response) == "FORBIDDEN"
        assert response.get_json()["error"]["details"]["required_permissions"] == [CATALOG]


def test_employee_with_catalog_permission_manages_products(owner_a, make_api, catalog, db_app):
    manager, _created = employee_session(make_api, owner_a, [CATALOG])
    product = create_product(manager, catalog["mathi"], size_grade="SMALL")
    edited = manager.request("PATCH", f"{PRODUCTS}/{product['id']}", json={"sort_order": 4})
    assert edited.status_code == 200
    assert upload_product_photo(manager, product["id"], image_bytes()).status_code == 201
    assert manager.post(f"{PRODUCTS}/{product['id']}/deactivate").status_code == 200
    # The owner sees the employee's product: it belongs to the stall
    owner_view = owner_a.get(f"{PRODUCTS}/{product['id']}").get_json()["product"]
    assert owner_view["sort_order"] == 4 and owner_view["is_active"] is False
    with db_app.app_context():
        roles = set(
            db.session.execute(
                sa.text("SELECT actor_role FROM audit_logs WHERE entity_public_id = :p"),
                {"p": product["id"]},
            ).scalars()
        )
    assert roles == {"EMPLOYEE"}


def test_employee_of_one_stall_cannot_reach_another(owner_a, owner_b, product_b, make_api, catalog):
    manager_a, _ = employee_session(make_api, owner_a, [CATALOG])
    assert manager_a.get(f"{PRODUCTS}/{product_b['id']}").status_code == 404
    for response in _write_attempts(manager_a, product_b, catalog):
        assert response.status_code == 404
    foreign = manager_a.get(PRODUCTS, headers={"X-Tenant-ID": owner_b.tenant_id})
    assert code(foreign) == "NO_TENANT_ACCESS"
    photo_url = product_b["photos"][0]["url"]
    assert manager_a.get(photo_url).status_code == 404
    assert owner_a.get(photo_url).status_code == 404


def test_customers_admins_and_anonymous_users_cannot_use_product_apis(
    owner_a, make_api, admin, catalog
):
    product = create_product(owner_a, catalog["ayala"])
    customer = make_api()
    customer.post("/api/v1/auth/register/customer", customer_payload())
    for client in (customer, admin):
        for response in (
            client.get(PRODUCTS, headers={"X-Tenant-ID": owner_a.tenant_id}),
            client.post(PRODUCTS, {"species": catalog["ayala"]}),
            *_write_attempts(client, product, catalog),
        ):
            assert response.status_code == 403 and code(response) == "NO_TENANT_ACCESS"
    anonymous = make_api()
    for response in (
        anonymous.get(PRODUCTS),
        anonymous.post(PRODUCTS, {"species": catalog["ayala"]}),
        *_write_attempts(anonymous, product, catalog),
    ):
        assert response.status_code == 401


def test_suspended_stall_catalog_is_read_only(owner_a, admin, catalog):
    from tests.stall_helpers import SESSIONS_ALL_DAY, upload

    product = create_product(owner_a, catalog["ayala"])
    # Complete the stall, get it approved, then suspend it
    assert upload(owner_a, image_bytes(), kind="cover").status_code == 201
    owner_a.put("/api/v1/stall/hours", {"sessions": SESSIONS_ALL_DAY})
    owner_a.post("/api/v1/stall/submit")
    admin.post(f"/api/v1/admin/tenants/{owner_a.tenant_id}/approve", {"note": "ok"})
    suspended = admin.post(
        f"/api/v1/admin/tenants/{owner_a.tenant_id}/suspend",
        {"reason_code": "FOOD_SAFETY", "note": "Licence expired"},
    )
    assert suspended.status_code == 200, suspended.get_json()
    assert owner_a.get(PRODUCTS).status_code == 200
    blocked = owner_a.request("PATCH", f"{PRODUCTS}/{product['id']}", json={"sort_order": 1})
    assert blocked.status_code == 403 and code(blocked) == "TENANT_SUSPENDED"


# ---------------------------------------------------------------- database level


def _rows(app, sql, **params):
    with app.app_context():
        return db.session.execute(sa.text(sql), params).all()


@pytest.fixture
def two_catalogs(owner_a, owner_b, catalog, db_app):
    a = create_product(owner_a, catalog["ayala"])
    response = upload_product_photo(owner_a, a["id"], image_bytes())
    assert response.status_code == 201
    b = create_product(owner_b, catalog["mathi"])
    assert upload_product_photo(owner_b, b["id"], image_bytes()).status_code == 201
    rows = _rows(
        db_app,
        "SELECT p.tenant_id, p.stall_id, p.id, ph.media_id, p.species_id FROM products p "
        "JOIN product_photos ph ON ph.product_id = p.id ORDER BY p.id",
    )
    keys = ("tenant", "stall", "product", "media", "species")
    return dict(zip(keys, rows[0], strict=True)), dict(zip(keys, rows[1], strict=True))


@pytest.mark.parametrize(
    "statement",
    [
        # product claiming tenant A but placed in stall B
        "INSERT INTO products (public_id, tenant_id, stall_id, species_id, size_grade, sale_unit,"
        " stock_unit, min_qty, qty_step) VALUES ('01JBZ3M5Q8W4E2R6T7Y9V0A1BP', :ta, :sb, :sp,"
        " 'X', 'KG', 'G', 250, 250)",
        # moving A's product into stall B
        "UPDATE products SET stall_id = :sb WHERE id = :pa",
        # photo row of stall A pointing at B's product
        "INSERT INTO product_photos (tenant_id, stall_id, product_id, media_id)"
        " VALUES (:ta, :sa, :pb, :ma)",
        # A's product using B's image
        "UPDATE product_photos SET media_id = :mb WHERE product_id = :pa",
        # photo row claiming tenant A for B's stall and product
        "INSERT INTO product_photos (tenant_id, stall_id, product_id, media_id)"
        " VALUES (:ta, :sb, :pb, :mb)",
    ],
)
def test_database_rejects_cross_stall_catalog_links(db_app, two_catalogs, statement):
    a, b = two_catalogs
    params = {
        "ta": a["tenant"],
        "sa": a["stall"],
        "sb": b["stall"],
        "pa": a["product"],
        "pb": b["product"],
        "ma": a["media"],
        "mb": b["media"],
        "sp": a["species"],
    }
    with db_app.app_context():
        with pytest.raises(IntegrityError):
            db.session.execute(sa.text(statement), params)
        db.session.rollback()


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE products SET stock_unit = 'PC' WHERE id = :pa",  # KG must be stocked in grams
        "UPDATE products SET min_qty = 300, qty_step = 250 WHERE id = :pa",
        "UPDATE products SET sale_unit = 'PIECE_WEIGHED' WHERE id = :pa",  # no piece weight
        "UPDATE products SET sale_unit = 'PACK', stock_unit = 'PC' WHERE id = :pa",
        "UPDATE products SET form = 'CANNED' WHERE id = :pa",
        "UPDATE products SET max_qty_per_order = 100 WHERE id = :pa",  # below min_qty
    ],
)
def test_database_enforces_product_unit_rules(db_app, two_catalogs, statement):
    from sqlalchemy.exc import OperationalError

    a, _ = two_catalogs
    with db_app.app_context():
        with pytest.raises((IntegrityError, OperationalError)):
            db.session.execute(sa.text(statement), {"pa": a["product"]})
        db.session.rollback()


def test_photo_upload_is_stored_under_the_callers_tenant(db_app, two_catalogs):
    a, b = two_catalogs
    for side in (a, b):
        owner_tenant = _rows(db_app, "SELECT tenant_id FROM media WHERE id = :m", m=side["media"])[
            0
        ][0]
        assert owner_tenant == side["tenant"]
