"""Simultaneous walk-in sales and credit against real MySQL (BR-M11-7, BR-M11-8, BR-M14-2).

Each race starts N threads together (a barrier). Every thread sends a real API request
through its own test client carrying the same logged-in session, so each request has its
own app context, session and database connection. The checks: one sale per
client_txn_id, no oversold stock, no credit limit beaten by a race, gapless receipt
numbers and a stock ledger that still reconciles.
"""

import uuid

import pytest

from tests.helpers import Api, code
from tests.inventory_helpers import fully_reconciled, ids, level, run_concurrently
from tests.purchase_helpers import count
from tests.sales_helpers import (
    CUSTOMERS,
    add_customer,
    counter_stall,
    enable_credit,
    line,
    pay,
    sell,
)
from tests.stall_helpers import admin_client

pytestmark = pytest.mark.db


@pytest.fixture
def admin(db_app, make_api):
    return admin_client(db_app, make_api)


@pytest.fixture
def products(api, db_app, admin):
    return counter_stall(api, db_app, admin)


def clone(app, api: Api) -> Api:
    """A new client holding the same session cookies (one client per thread)."""
    copy = Api(app.test_client())
    for cookie in api.client._cookies.values():
        copy.client.set_cookie(
            cookie.key,
            cookie.value,
            domain=cookie.domain,
            path=cookie.path,
            origin_only=cookie.origin_only,
        )
    return copy


def race(app, api: Api, n: int, send):
    """send(client, i) in n threads at once; returns the responses."""
    clients = [clone(app, api) for _ in range(n)]
    results = run_concurrently(app, n, lambda i: send(clients[i], i))
    assert all(status == "ok" for status, _ in results), results
    return [response for _, response in results]


def test_double_tap_records_one_sale(api, db_app, products):
    """BR-M11-8: the same submission arriving five times at once is one sale."""
    txn = str(uuid.uuid4())
    responses = race(
        db_app,
        api,
        5,
        lambda client, i: sell(
            client, [line(products["mathi"], 1000)], [pay("CASH", 160)], client_txn_id=txn
        ),
    )
    statuses = sorted(r.status_code for r in responses)
    assert statuses == [200, 200, 200, 200, 201], [r.get_json() for r in responses]
    assert {r.get_json()["sale"]["id"] for r in responses} == {
        next(r for r in responses if r.status_code == 201).get_json()["sale"]["id"]
    }
    assert count(db_app, "walkin_sales") == 1 and count(db_app, "payments") == 1
    assert level(db_app, ids(db_app, products["mathi"]).product_id)["on_hand"] == 9_000
    assert fully_reconciled(db_app)


def test_two_counters_selling_the_last_crabs(api, db_app, products):
    """12 crabs in stock, two counters each selling 8: one sale, no negative stock."""
    responses = race(
        db_app,
        api,
        2,
        lambda client, i: sell(client, [line(products["njandu"], 8)], [pay("CASH", 1440)]),
    )
    assert sorted(r.status_code for r in responses) == [201, 422]
    loser = next(r for r in responses if r.status_code == 422)
    assert code(loser) == "INSUFFICIENT_STOCK"
    assert count(db_app, "walkin_sales") == 1
    assert fully_reconciled(db_app)


def test_parallel_sales_get_gapless_receipt_numbers(api, db_app, products):
    """BR-M11-7: six simultaneous sales get receipts 1..6 with no gap or repeat."""
    responses = race(
        db_app,
        api,
        6,
        lambda client, i: sell(client, [line(products["mathi"], 500)], [pay("CASH", 80)]),
    )
    assert all(r.status_code == 201 for r in responses), [r.get_json() for r in responses]
    numbers = sorted(int(r.get_json()["sale"]["receipt_number"][-6:]) for r in responses)
    assert numbers == [1, 2, 3, 4, 5, 6]
    assert fully_reconciled(db_app)


def test_credit_limit_holds_under_simultaneous_sales(api, db_app, products):
    """BR-M14-2: limit Rs 1,000; two Rs 720 credit sales at once - only one fits."""
    customer = add_customer(api)
    assert enable_credit(api, customer["id"], limit="1000").status_code == 201
    responses = race(
        db_app,
        api,
        2,
        lambda client, i: sell(
            client,
            [line(products["njandu"], 4)],
            [pay("CREDIT", 720)],
            customer=customer["id"],
        ),
    )
    assert sorted(r.status_code for r in responses) == [201, 422], [r.get_json() for r in responses]
    loser = next(r for r in responses if r.status_code == 422)
    assert code(loser) == "CREDIT_LIMIT_EXCEEDED"
    detail = api.get(f"{CUSTOMERS}/{customer['id']}").get_json()["customer"]["credit"]
    assert detail["balance"] == "720.00"
    assert count(db_app, "credit_transactions") == 1
    assert fully_reconciled(db_app)
