"""Supplier master and supplier history (SRS M07-F1, BR-M07-5)."""

import pytest
import sqlalchemy as sa

from app.extensions import db
from tests.helpers import code, employee_session
from tests.purchase_helpers import (
    SUPPLIERS,
    complete,
    create_purchase,
    create_supplier,
    stall_with_products,
)
from tests.stall_helpers import admin_client

pytestmark = pytest.mark.db


@pytest.fixture
def admin(db_app, make_api):
    return admin_client(db_app, make_api)


@pytest.fixture
def products(api, db_app, admin):
    return stall_with_products(api, db_app, admin)


@pytest.fixture
def owner(api, products):
    return api


def test_add_and_edit_a_supplier(owner, db_app):
    supplier = create_supplier(
        owner, location_text="Neendakara harbour, Kollam", notes="<b>Pays</b> weekly"
    )
    assert supplier["name"] == "Neendakara Harbour Traders"
    assert supplier["supplier_type"] == "AUCTIONEER"
    assert supplier["phone"] == "+919847300001"
    assert supplier["notes"] == "Pays weekly"  # HTML stripped
    assert supplier["is_active"] is True

    response = owner.request(
        "PATCH",
        f"{SUPPLIERS}/{supplier['id']}",
        json={"name": "Neendakara Traders", "supplier_type": "WHOLESALER", "phone": None},
    )
    assert response.status_code == 200, response.get_json()
    edited = response.get_json()["supplier"]
    assert (edited["name"], edited["supplier_type"], edited["phone"]) == (
        "Neendakara Traders",
        "WHOLESALER",
        None,
    )
    assert edited["location_text"] == "Neendakara harbour, Kollam"  # untouched
    with db_app.app_context():
        actions = list(
            db.session.execute(
                sa.text("SELECT action FROM audit_logs WHERE entity_public_id = :p ORDER BY id"),
                {"p": supplier["id"]},
            ).scalars()
        )
    assert actions == ["supplier.created", "supplier.updated"]


def test_phone_is_unique_per_stall(owner):
    first = create_supplier(owner)
    dup = owner.post(SUPPLIERS, {"name": "Other", "phone": "+91 98473 00001"})
    assert dup.status_code == 409 and code(dup) == "SUPPLIER_DUPLICATE"
    assert dup.get_json()["error"]["details"]["existing_supplier_id"] == first["id"]
    second = create_supplier(owner, name="Kumaran", phone="9847300002")
    clash = owner.request("PATCH", f"{SUPPLIERS}/{second['id']}", json={"phone": "9847300001"})
    assert code(clash) == "SUPPLIER_DUPLICATE"
    # Suppliers without a phone don't clash
    owner.post(SUPPLIERS, {"name": "No phone one"})
    assert owner.post(SUPPLIERS, {"name": "No phone two"}).status_code == 201


def test_supplier_validation(owner):
    for body, field in [
        ({}, "name"),
        ({"name": "X"}, "name"),
        ({"name": "Kumaran", "phone": "12345"}, "phone"),
        ({"name": "Kumaran", "supplier_type": "FRIEND"}, "supplier_type"),
        ({"name": "Kumaran", "balance": "100"}, "balance"),
    ]:
        response = owner.post(SUPPLIERS, body)
        assert code(response) == "VALIDATION_FAILED", body
        assert field in response.get_json()["error"]["details"]["fields"]
    missing = owner.get(f"{SUPPLIERS}/01JBZ3M5Q8W4E2R6T7Y9V0A1BP")
    assert missing.status_code == 404 and code(missing) == "SUPPLIER_NOT_FOUND"


def test_list_search_and_deactivate(owner):
    a = create_supplier(owner, name="Neendakara Traders", phone="9847300001")
    create_supplier(owner, name="Kumaran Boats", phone="9847300002", supplier_type="BOAT_OWNER")
    create_supplier(owner, name="Vypin Fish Farm", phone="9847300003", supplier_type="FARM")

    def names(**params):
        query = "&".join(f"{k}={v}" for k, v in params.items())
        return [s["name"] for s in owner.get(f"{SUPPLIERS}?{query}").get_json()["suppliers"]]

    assert names() == ["Kumaran Boats", "Neendakara Traders", "Vypin Fish Farm"]
    assert names(q="kumar") == ["Kumaran Boats"]
    assert names(q="300003") == ["Vypin Fish Farm"]  # phone digits
    assert names(supplier_type="FARM") == ["Vypin Fish Farm"]

    off = owner.post(f"{SUPPLIERS}/{a['id']}/deactivate")
    assert off.get_json()["supplier"]["is_active"] is False
    assert names() == ["Kumaran Boats", "Vypin Fish Farm"]
    assert names(status="inactive") == ["Neendakara Traders"]
    assert len(names(status="all")) == 3
    on = owner.post(f"{SUPPLIERS}/{a['id']}/activate")
    assert on.get_json()["supplier"]["is_active"] is True


def test_supplier_history(owner, products):
    supplier = create_supplier(owner)
    first = create_purchase(
        owner,
        [
            {"product": products["mathi"], "quantity": 60000, "rate": "90"},
            {"product": products["ayala"], "quantity": 44000, "amount": "8800"},
        ],
        supplier=supplier["id"],
        charges=[{"charge_type": "TRANSPORT", "amount": "500"}],
    )
    assert complete(owner, first["id"]).status_code == 200
    second = create_purchase(
        owner,
        [{"product": products["mathi"], "quantity": 20000, "rate": "95"}],
        supplier=supplier["id"],
    )
    assert complete(owner, second["id"]).status_code == 200
    draft = create_purchase(  # drafts are listed but not counted
        owner,
        [{"product": products["ayala"], "quantity": 1000, "rate": "210"}],
        supplier=supplier["id"],
    )
    create_purchase(  # another supplier's purchase is not in this history
        owner,
        [{"product": products["ayala"], "quantity": 1000, "rate": "210"}],
        supplier_name="Someone else",
    )

    history = owner.get(f"{SUPPLIERS}/{supplier['id']}/history").get_json()
    assert history["summary"]["completed_purchases"] == 2
    # 5400 + 8800 + 500 + 1900
    assert history["summary"]["total_amount"] == "16600.00"
    assert {p["id"] for p in history["purchases"]} == {first["id"], second["id"], draft["id"]}
    by_product = {p["product"]["display_name"]["en"]: p for p in history["products"]}
    assert by_product["Mathi"]["quantity"] == 80000
    assert by_product["Mathi"]["quantity_display"] == "80.000"
    assert by_product["Mathi"]["amount"] == "7300.00"
    assert by_product["Ayala — Medium"]["quantity_display"] == "44.000"

    detail = owner.get(f"{SUPPLIERS}/{supplier['id']}").get_json()
    assert detail["summary"]["completed_purchases"] == 2
    paged = owner.get(f"{SUPPLIERS}/{supplier['id']}/history?limit=1").get_json()
    assert len(paged["purchases"]) == 1 and paged["has_more"] is True


def test_supplier_permissions(owner, make_api):
    supplier = create_supplier(owner)
    buyer, _ = employee_session(make_api, owner, ["purchases.manage"])
    # Purchase staff can pick suppliers but not edit them
    assert buyer.get(SUPPLIERS).status_code == 200
    assert buyer.get(f"{SUPPLIERS}/{supplier['id']}/history").status_code == 200
    denied = buyer.post(SUPPLIERS, {"name": "New One"})
    assert denied.status_code == 403
    assert denied.get_json()["error"]["details"]["required_permissions"] == ["suppliers.manage"]
    assert buyer.post(f"{SUPPLIERS}/{supplier['id']}/deactivate").status_code == 403


def test_staff_without_supplier_or_purchase_rights_are_refused(owner, make_api):
    create_supplier(owner)
    seller, _ = employee_session(make_api, owner, ["walkin.sell"])
    response = seller.get(SUPPLIERS)
    assert response.status_code == 403
    assert response.get_json()["error"]["details"]["required_any_of"] == [
        "suppliers.manage",
        "purchases.manage",
    ]
