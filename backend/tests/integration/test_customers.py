"""Stall customer list: profile, phone, address, notes, status, purchase history,
permissions and stall isolation (SRS M13)."""

import pytest

from tests.helpers import code, employee_session
from tests.purchase_helpers import count
from tests.sales_helpers import CUSTOMERS, add_customer, counter_stall, line, pay, sell
from tests.stall_helpers import admin_client

pytestmark = pytest.mark.db


@pytest.fixture
def admin(db_app, make_api):
    return admin_client(db_app, make_api)


@pytest.fixture
def products(api, db_app, admin):
    return counter_stall(api, db_app, admin)


@pytest.fixture
def owner(api, products):
    return api


def test_add_customer_with_profile_address_and_notes(owner, db_app):
    response = owner.post(
        CUSTOMERS,
        {
            "name": "  Hotel  Sagara ",
            "phone": "+91 98470 12345",
            "customer_type": "HOTEL",
            "address_line": "12 Beach Road",
            "landmark": "Near the lighthouse",
            "locality": "Fort Kochi",
            "pincode": "682001",
            "notes": "Prefers medium pieces",
            "tags": ["Hotel", "Weekly", "Hotel"],
        },
    )
    assert response.status_code == 201, response.get_json()
    customer = response.get_json()["customer"]
    assert customer["name"] == "Hotel Sagara"
    assert customer["phone"] == "+919847012345"
    assert customer["customer_type"] == "HOTEL" and customer["status"] == "ACTIVE"
    assert customer["address"] == {
        "address_line": "12 Beach Road",
        "landmark": "Near the lighthouse",
        "locality": "Fort Kochi",
        "pincode": "682001",
    }
    assert customer["notes"] == "Prefers medium pieces"
    assert customer["tags"] == ["Hotel", "Weekly"]
    assert customer["source"] == "MANUAL" and customer["credit"] is None
    assert customer["stats"] == {
        "sales_count": 0,
        "total_spend": "0.00",
        "credit_sales_total": "0.00",
        "last_visit_at": None,
    }
    assert count(db_app, "audit_logs", "action = 'customer.created'") == 1


def test_phone_is_unique_within_the_stall(owner):
    first = add_customer(owner, "Rajan", "9847012345")
    dup = owner.post(CUSTOMERS, {"name": "Rajan K", "phone": "09847012345"})
    assert dup.status_code == 409 and code(dup) == "CUSTOMER_DUPLICATE"
    assert dup.get_json()["error"]["details"]["existing_customer"]["id"] == first["id"]
    other = add_customer(owner, "Suma", "9847099999")
    clash = owner.request("PATCH", f"{CUSTOMERS}/{other['id']}", json={"phone": "9847012345"})
    assert code(clash) == "CUSTOMER_DUPLICATE"
    # Customers without a phone are fine (walk-ins often give only a name).
    assert owner.post(CUSTOMERS, {"name": "Chettan"}).status_code == 201
    assert owner.post(CUSTOMERS, {"name": "Chechi"}).status_code == 201


def test_update_notes_and_address(owner, db_app):
    customer = add_customer(owner)
    url = f"{CUSTOMERS}/{customer['id']}"
    response = owner.request("PATCH", url, json={"notes": "Pays on Saturdays"})
    assert response.get_json()["customer"]["notes"] == "Pays on Saturdays"
    response = owner.request(
        "PATCH", url, json={"locality": "Ernakulam", "pincode": "682011", "phone": None}
    )
    updated = response.get_json()["customer"]
    assert updated["address"]["locality"] == "Ernakulam" and updated["phone"] is None
    assert count(db_app, "audit_logs", "action = 'customer.notes_updated'") == 1
    assert count(db_app, "audit_logs", "action = 'customer.updated'") == 1
    assert code(owner.request("PATCH", url, json={})) == "VALIDATION_FAILED"
    assert code(owner.request("PATCH", url, json={"pincode": "12"})) == "VALIDATION_FAILED"


def test_status_block_unblock_archive(owner, db_app):
    customer = add_customer(owner)
    base = f"{CUSTOMERS}/{customer['id']}"
    assert code(owner.post(f"{base}/block", {})) == "VALIDATION_FAILED"  # reason required
    blocked = owner.post(f"{base}/block", {"reason": "Repeated no-shows"}).get_json()["customer"]
    assert blocked["status"] == "BLOCKED" and blocked["status_reason"] == "Repeated no-shows"
    assert blocked["status_changed_by"]["name"]
    assert code(owner.post(f"{base}/activate", {})) == "CUSTOMER_STATUS_INVALID"
    assert owner.post(f"{base}/unblock", {}).get_json()["customer"]["status"] == "ACTIVE"
    archived = owner.post(f"{base}/deactivate", {"reason": "Moved away"}).get_json()["customer"]
    assert archived["status"] == "INACTIVE"
    listed = owner.get(f"{CUSTOMERS}?status=INACTIVE").get_json()["customers"]
    assert [c["id"] for c in listed] == [customer["id"]]
    assert owner.post(f"{base}/activate", {}).get_json()["customer"]["status"] == "ACTIVE"
    assert count(db_app, "audit_logs", "action LIKE 'customer.%blocked'") == 2


def test_search_and_filters(owner):
    add_customer(owner, "Hotel Sagara", "9847012345", customer_type="HOTEL")
    add_customer(owner, "Rajan Menon", "9847055555")
    add_customer(owner, "Rajani", None)

    def names(query):
        return [c["name"] for c in owner.get(f"{CUSTOMERS}?{query}").get_json()["customers"]]

    assert names("q=raja") == ["Rajan Menon", "Rajani"]
    assert names("q=55555") == ["Rajan Menon"]
    assert names("customer_type=HOTEL") == ["Hotel Sagara"]
    assert names("q=50%25") == []  # LIKE wildcards are escaped
    page = owner.get(f"{CUSTOMERS}?limit=2").get_json()
    assert page["total"] == 3 and len(page["customers"]) == 2


def test_purchase_history_and_stats(owner, products):
    customer = add_customer(owner)
    other = add_customer(owner, "Suma", "9847099999")
    first = sell(
        owner, [line(products["mathi"], 1000)], [pay("CASH", 160)], customer=customer["id"]
    )
    assert first.status_code == 201, first.get_json()
    sell(owner, [line(products["njandu"], 2)], [pay("UPI_DIRECT", 360)], customer=customer["id"])
    sell(owner, [line(products["ayala"], 1000)], [pay("CASH", 300)], customer=other["id"])
    sell(owner, [line(products["ayala"], 500)], [pay("CASH", 150)])  # no customer

    history = owner.get(f"{CUSTOMERS}/{customer['id']}/history").get_json()
    assert [s["total_amount"] for s in history["sales"]] == ["360.00", "160.00"]
    assert history["sales"][0]["items"][0]["quantity_display"] == "2"
    assert history["stats"]["sales_count"] == 2 and history["stats"]["total_spend"] == "520.00"
    assert history["stats"]["last_visit_at"]

    # A voided sale leaves the totals; it is shown only when asked for.
    sale_id = first.get_json()["sale"]["id"]
    assert (
        owner.post(f"/api/v1/stall/sales/{sale_id}/void", {"reason": "Wrong fish"}).status_code
        == 200
    )
    history = owner.get(f"{CUSTOMERS}/{customer['id']}/history").get_json()
    assert history["stats"]["sales_count"] == 1 and len(history["sales"]) == 1
    every = owner.get(f"{CUSTOMERS}/{customer['id']}/history?include_voided=true").get_json()
    assert [s["status"] for s in every["sales"]] == ["COMPLETED", "VOIDED"]
    detail = owner.get(f"{CUSTOMERS}/{customer['id']}").get_json()["customer"]
    assert detail["stats"]["total_spend"] == "360.00"


def test_archived_customer_cant_be_used_for_a_sale(owner, products):
    customer = add_customer(owner)
    owner.post(f"{CUSTOMERS}/{customer['id']}/deactivate", {})
    response = sell(
        owner, [line(products["mathi"], 500)], [pay("CASH", 80)], customer=customer["id"]
    )
    assert code(response) == "CUSTOMER_INACTIVE"


def test_permissions(owner, make_api):
    seller, _ = employee_session(make_api, owner, ["walkin.sell"])
    # Counter staff can find and add a customer (M11-F4)...
    created = seller.post(CUSTOMERS, {"name": "Walk-in Ravi", "phone": "9847011111"})
    assert created.status_code == 201
    assert len(seller.get(CUSTOMERS).get_json()["customers"]) == 1
    customer_id = created.get_json()["customer"]["id"]
    # ...but not read the profile and history, edit notes or block.
    assert seller.get(f"{CUSTOMERS}/{customer_id}").status_code == 403
    assert seller.get(f"{CUSTOMERS}/{customer_id}/history").status_code == 403
    denied = seller.request("PATCH", f"{CUSTOMERS}/{customer_id}", json={"notes": "x"})
    assert denied.status_code == 403
    assert seller.post(f"{CUSTOMERS}/{customer_id}/block", {"reason": "Testing"}).status_code == 403


def test_customers_are_private_to_the_stall(api, owner, products, db_app, admin, make_api):
    """AC-M13-1 / BR-M13-2: stall B never sees stall A's customers or their sales."""
    mine = add_customer(owner)
    sell(owner, [line(products["mathi"], 1000)], [pay("CASH", 160)], customer=mine["id"])
    other = make_api()
    their_products = counter_stall(other, db_app, admin, n=2, catalog=products["_catalog"])
    # The same phone may exist at another stall: it's that stall's own record.
    theirs = add_customer(other, "Hotel Sagara", "9847012345")
    assert theirs["id"] != mine["id"] and theirs["stats"]["sales_count"] == 0
    assert [c["id"] for c in other.get(CUSTOMERS).get_json()["customers"]] == [theirs["id"]]
    for url in (f"{CUSTOMERS}/{mine['id']}", f"{CUSTOMERS}/{mine['id']}/history"):
        response = other.get(url)
        assert response.status_code == 404 and code(response) == "CUSTOMER_NOT_FOUND"
    patched = other.request("PATCH", f"{CUSTOMERS}/{mine['id']}", json={"notes": "x"})
    assert code(patched) == "CUSTOMER_NOT_FOUND"
    blocked = other.post(f"{CUSTOMERS}/{mine['id']}/block", {"reason": "Testing"})
    assert code(blocked) == "CUSTOMER_NOT_FOUND"
    # Another stall's customer can't be put on a sale.
    response = sell(
        other, [line(their_products["mathi"], 500)], [pay("CASH", 80)], customer=mine["id"]
    )
    assert code(response) == "CUSTOMER_NOT_FOUND"
    assert owner.get(f"{CUSTOMERS}/{mine['id']}").get_json()["customer"]["notes"] is None
