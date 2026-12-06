"""Customer credit through the API (SRS M14): enabling credit, credit sales with limit and
overdue rules, repayments, balances, transaction history, statements, receivables,
write-offs, voids, permissions and the immutable ledger."""

from datetime import timedelta

import pytest
import sqlalchemy as sa

from app.extensions import db
from app.modules.inventory.common import today_ist
from tests.helpers import code, employee_session
from tests.purchase_helpers import count
from tests.sales_helpers import (
    CUSTOMERS,
    RECEIVABLES,
    SALES,
    add_customer,
    counter_stall,
    enable_credit,
    line,
    pay,
    repay,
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


@pytest.fixture
def owner(api, products):
    return api


@pytest.fixture
def hotel(owner):
    """Hotel Sagara with credit: limit Rs 20,000, weekly."""
    customer = add_customer(owner, customer_type="HOTEL")
    response = enable_credit(owner, customer["id"])
    assert response.status_code == 201, response.get_json()
    return customer


def credit_sale(api, products, customer_id, crabs: int, cash=0, **extra):
    """Crabs at Rs 180 each, partly in cash, the rest on credit."""
    total = 180 * crabs
    payments = [pay("CREDIT", total - cash)] + ([pay("CASH", cash)] if cash else [])
    return sell(api, [line(products["njandu"], crabs)], payments, customer=customer_id, **extra)


def balance(api, customer_id) -> str:
    return api.get(f"{CUSTOMERS}/{customer_id}").get_json()["customer"]["credit"]["balance"]


def test_enable_credit_rules(owner, db_app, make_api):
    no_phone = owner.post(CUSTOMERS, {"name": "Chettan"}).get_json()["customer"]
    assert code(enable_credit(owner, no_phone["id"])) == "CREDIT_CUSTOMER_PHONE_REQUIRED"
    customer = add_customer(owner)
    response = enable_credit(owner, customer["id"], limit="20000", cycle="WEEKLY")
    assert response.status_code == 201
    summary = response.get_json()["credit"]
    assert summary["credit_limit"] == "20000.00" and summary["balance"] == "0.00"
    assert summary["available"] == "20000.00" and summary["grace_days"] == 7
    assert summary["status"] == "ACTIVE" and summary["is_overdue"] is False
    assert code(enable_credit(owner, customer["id"])) == "CREDIT_ALREADY_ENABLED"
    assert code(enable_credit(owner, customer["id"], limit="1000000.01")) == "VALIDATION_FAILED"
    assert count(db_app, "audit_logs", "action = 'credit.enabled'") == 1
    # credit.manage is owner-only: an employee can't be given it.
    collector, _ = employee_session(make_api, owner, ["credit.collect", "customers.view"])
    other = add_customer(owner, "Suma", "9847099999")
    assert enable_credit(collector, other["id"]).status_code == 403


def test_credit_sale_and_partial_cash(owner, products, hotel, db_app):
    """M14-F2: Rs 200 cash + the rest on credit."""
    response = credit_sale(owner, products, hotel["id"], crabs=5, cash=200)
    assert response.status_code == 201, response.get_json()
    sale = response.get_json()["sale"]
    assert sale["total_amount"] == "900.00"
    assert sale["paid_amount"] == "200.00" and sale["credit_amount"] == "700.00"
    assert [p["method"] for p in sale["payments"]] == ["CASH"]  # credit isn't a payment
    assert balance(owner, hotel["id"]) == "700.00"
    ledger = owner.get(f"{CUSTOMERS}/{hotel['id']}/credit/transactions").get_json()
    entry = ledger["transactions"][0]
    assert entry["type"] == "SALE" and entry["debit"] == "700.00"
    assert entry["balance_after"] == "700.00"
    assert entry["sale"]["receipt_number"] == sale["receipt_number"]
    summary = owner.get(f"{SALES}/daily-summary").get_json()
    assert summary["credit_sales"] == "700.00" and summary["payments_by_method"]["CASH"] == "200.00"


def test_credit_needs_an_enabled_active_account(owner, products, db_app):
    plain = add_customer(owner, "Suma", "9847099999")
    assert code(credit_sale(owner, products, plain["id"], crabs=1)) == "CREDIT_NOT_ENABLED"
    customer = add_customer(owner)
    enable_credit(owner, customer["id"])
    owner.request("PATCH", f"{CUSTOMERS}/{customer['id']}/credit", json={"status": "SUSPENDED"})
    assert code(credit_sale(owner, products, customer["id"], crabs=1)) == "CREDIT_SUSPENDED"
    owner.request("PATCH", f"{CUSTOMERS}/{customer['id']}/credit", json={"status": "ACTIVE"})
    owner.post(f"{CUSTOMERS}/{customer['id']}/block", {"reason": "Cheque bounced"})
    assert code(credit_sale(owner, products, customer["id"], crabs=1)) == "CUSTOMER_BLOCKED"
    # A blocked customer can still pay cash at the counter.
    cash = sell(owner, [line(products["njandu"], 1)], [pay("CASH", 180)], customer=customer["id"])
    assert cash.status_code == 201
    assert count(db_app, "credit_transactions") == 0


def test_ac_m14_1_limit_and_owner_override(owner, products, make_api, db_app):
    """AC-M14-1 scaled to the test stock (12 crabs): limit Rs 1,440 with Rs 720 owed, so a
    Rs 900 credit sale exceeds it and needs the owner's override with a reason."""
    customer = add_customer(owner)
    enable_credit(owner, customer["id"], limit="20000")
    seller, _ = employee_session(make_api, owner, ["walkin.sell", "credit.sell"])
    assert credit_sale(seller, products, customer["id"], crabs=4).status_code == 201  # 720
    owner.request("PATCH", f"{CUSTOMERS}/{customer['id']}/credit", json={"credit_limit": "1440"})
    over = credit_sale(seller, products, customer["id"], crabs=5)
    assert over.status_code == 422 and code(over) == "CREDIT_LIMIT_EXCEEDED"
    assert over.get_json()["error"]["details"] == {
        "credit_limit": "1440.00",
        "balance": "720.00",
        "available": "720.00",
        "requested": "900.00",
    }
    staff_override = credit_sale(
        seller, products, customer["id"], crabs=5, credit_override_reason="Wedding order"
    )
    assert code(staff_override) == "CREDIT_OVERRIDE_NOT_PERMITTED"
    by_owner = credit_sale(
        owner, products, customer["id"], crabs=5, credit_override_reason="Wedding order"
    )
    assert by_owner.status_code == 201, by_owner.get_json()
    assert balance(owner, customer["id"]) == "1620.00"
    assert count(db_app, "audit_logs", "action = 'credit.limit_overridden'") == 1
    # Within the limit no reason is needed and none is stored.
    assert count(db_app, "credit_transactions", "limit_override_reason IS NOT NULL") == 1
    # Refused sales leave nothing behind.
    assert count(db_app, "walkin_sales") == 2


def test_credit_sale_needs_credit_sell_permission(owner, products, hotel, make_api):
    seller, _ = employee_session(make_api, owner, ["walkin.sell"])
    response = credit_sale(seller, products, hotel["id"], crabs=1)
    assert response.status_code == 403
    assert response.get_json()["error"]["details"]["required_permissions"] == ["credit.sell"]


def test_overdue_customer_is_blocked_from_new_credit(owner, products, hotel, monkeypatch):
    """BR-M14-3: weekly cycle + 7 days grace; after that only cash or UPI."""
    assert credit_sale(owner, products, hotel["id"], crabs=2).status_code == 201
    later = today_ist() + timedelta(days=15)
    monkeypatch.setattr("app.modules.customers.credit.today_ist", lambda: later)
    response = credit_sale(owner, products, hotel["id"], crabs=1)
    assert response.status_code == 422 and code(response) == "CREDIT_OVERDUE_BLOCKED"
    assert response.get_json()["error"]["details"]["oldest_unpaid_date"] == today_ist().isoformat()
    summary = owner.get(f"{CUSTOMERS}/{hotel['id']}").get_json()["customer"]["credit"]
    assert summary["is_overdue"] is True
    cash = sell(owner, [line(products["njandu"], 1)], [pay("CASH", 180)], customer=hotel["id"])
    assert cash.status_code == 201
    # Paying it off lifts the block.
    assert repay(owner, hotel["id"], 360).status_code == 201
    assert credit_sale(owner, products, hotel["id"], crabs=1).status_code == 201


def test_repayments_balance_and_history(owner, products, hotel, db_app, make_api):
    credit_sale(owner, products, hotel["id"], crabs=10)  # 1,800
    collector, _ = employee_session(make_api, owner, ["credit.collect"])
    response = repay(collector, hotel["id"], 1000, method="UPI_DIRECT", upi_utr="412345678901")
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert body["credit"]["balance"] == "800.00" and body["warnings"] == []
    assert body["payment"]["method"] == "UPI_DIRECT" and body["payment"]["upi_utr"]
    # Idempotent: the same client_txn_id records once.
    key = "0b7d4f1e-0000-4000-8000-000000000001"
    first = repay(owner, hotel["id"], 300, client_txn_id=key)
    again = repay(owner, hotel["id"], 300, client_txn_id=key)
    assert (first.status_code, again.status_code) == (201, 200)
    assert code(repay(owner, hotel["id"], 301, client_txn_id=key)) == "IDEMPOTENCY_KEY_REUSED"
    assert balance(owner, hotel["id"]) == "500.00"
    # An advance up to Rs 10,000 above the balance is allowed, with a warning.
    too_much = repay(owner, hotel["id"], "10500.01")
    assert code(too_much) == "REPAYMENT_EXCEEDS_BALANCE"
    advance = repay(owner, hotel["id"], 1500).get_json()
    assert advance["credit"]["balance"] == "-1000.00" and advance["credit"]["advance"] == "1000.00"
    assert advance["warnings"] == ["ADVANCE_RECORDED"]
    history = owner.get(f"{CUSTOMERS}/{hotel['id']}/credit/transactions").get_json()
    assert [(t["type"], t["amount"], t["balance_after"]) for t in history["transactions"]] == [
        ("REPAYMENT", "-1500.00", "-1000.00"),
        ("REPAYMENT", "-300.00", "500.00"),
        ("REPAYMENT", "-1000.00", "800.00"),
        ("SALE", "1800.00", "1800.00"),
    ]
    # Cached balance = ledger sum (DATABASE_DESIGN §8.10).
    with db_app.app_context():
        mismatched = db.session.execute(
            sa.text(
                "SELECT ca.id FROM credit_accounts ca JOIN (SELECT credit_account_id, "
                "SUM(amount) bal FROM credit_transactions GROUP BY credit_account_id) t "
                "ON t.credit_account_id = ca.id WHERE ca.balance <> t.bal"
            )
        ).all()
    assert mismatched == []
    summary = owner.get(f"{SALES}/daily-summary").get_json()
    assert summary["credit_collected_by_method"]["CASH"] == "1800.00"
    assert summary["cash_in_hand"] == "1800.00"
    # Backdating is limited.
    old = repay(owner, hotel["id"], 10, payment_date=(today_ist() - timedelta(days=31)).isoformat())
    assert code(old) == "VALIDATION_FAILED"


def test_ac_m14_3_voiding_a_credit_sale_reverses_it(owner, products, hotel, db_app):
    sale = credit_sale(owner, products, hotel["id"], crabs=5, cash=200).get_json()["sale"]
    assert balance(owner, hotel["id"]) == "700.00"
    assert owner.post(f"{SALES}/{sale['id']}/void", {"reason": "Wrong customer"}).status_code == 200
    assert balance(owner, hotel["id"]) == "0.00"
    types = [
        t["type"]
        for t in owner.get(f"{CUSTOMERS}/{hotel['id']}/credit/transactions").get_json()[
            "transactions"
        ]
    ]
    assert types == ["REVERSAL", "SALE"]
    aging = owner.get(f"{CUSTOMERS}/{hotel['id']}").get_json()["customer"]["credit"]["aging"]
    assert all(v == "0.00" for v in aging.values())


def test_statement_and_receivables(owner, products, hotel, db_app):
    credit_sale(owner, products, hotel["id"], crabs=10)
    repay(owner, hotel["id"], 600)
    other = add_customer(owner, "Restaurant Malabar", "9847088888", customer_type="RESTAURANT")
    enable_credit(owner, other["id"], limit="5000", cycle="MONTHLY")
    credit_sale(owner, products, other["id"], crabs=2)

    statement = owner.get(f"{CUSTOMERS}/{hotel['id']}/credit/statement").get_json()
    assert statement["opening_balance"] == "0.00" and statement["closing_balance"] == "1200.00"
    assert [e["running_balance"] for e in statement["entries"]] == ["1800.00", "1200.00"]
    assert statement["totals"] == {
        "sales": "1800.00",
        "repayments": "600.00",
        "write_offs": "0.00",
        "reversals": "0.00",
    }
    assert statement["customer"]["name"] == "Hotel Sagara"
    assert statement["stall"]["phone"] and statement["credit"]["aging"]["0-7"] == "1200.00"
    later = owner.get(
        f"{CUSTOMERS}/{hotel['id']}/credit/statement?date_from="
        f"{(today_ist() + timedelta(days=1)).isoformat()}&date_to="
        f"{(today_ist() + timedelta(days=2)).isoformat()}"
    ).get_json()
    assert later["opening_balance"] == "1200.00" and later["entries"] == []

    receivables = owner.get(RECEIVABLES).get_json()
    assert receivables["count"] == 2
    assert receivables["totals"]["balance"] == "1560.00"
    assert [a["customer"]["name"] for a in receivables["accounts"]] == [
        "Hotel Sagara",
        "Restaurant Malabar",
    ]
    assert receivables["aging"]["0-7"] == "1560.00"


def test_write_off_and_close(owner, products, hotel, db_app, make_api):
    credit_sale(owner, products, hotel["id"], crabs=2)  # 360
    close = owner.request("PATCH", f"{CUSTOMERS}/{hotel['id']}/credit", json={"status": "CLOSED"})
    assert code(close) == "CREDIT_BALANCE_NOT_ZERO"
    url = f"{CUSTOMERS}/{hotel['id']}/credit/write-offs"
    body = {"client_txn_id": "0b7d4f1e-0000-4000-8000-000000000002", "reason": "Hotel closed"}
    assert code(owner.post(url, {**body, "amount": "360.01"})) == "WRITE_OFF_EXCEEDS_BALANCE"
    response = owner.post(url, {**body, "amount": "360"})
    assert response.status_code == 201 and response.get_json()["credit"]["balance"] == "0.00"
    assert owner.post(url, {**body, "amount": "360"}).status_code == 200  # repeat: no change
    assert count(db_app, "credit_transactions", "txn_type = 'WRITE_OFF'") == 1
    closed = owner.request(
        "PATCH",
        f"{CUSTOMERS}/{hotel['id']}/credit",
        json={"status": "CLOSED", "reason": "Business closed"},
    )
    assert closed.get_json()["credit"]["status"] == "CLOSED"
    assert code(repay(owner, hotel["id"], 10)) == "CREDIT_SUSPENDED"
    collector, _ = employee_session(make_api, owner, ["credit.collect"])
    assert collector.post(url, {**body, "amount": "1"}).status_code == 403


def test_credit_ledger_is_immutable(owner, products, hotel, db_app):
    credit_sale(owner, products, hotel["id"], crabs=1)
    with db_app.app_context():
        for statement in (
            "UPDATE credit_transactions SET amount = 1",
            "DELETE FROM credit_transactions",
        ):
            with pytest.raises(sa.exc.DBAPIError) as info:
                db.session.execute(sa.text(statement))
            assert "append-only" in str(info.value)
            db.session.rollback()
    assert balance(owner, hotel["id"]) == "180.00"


def test_credit_is_private_to_the_stall(owner, products, hotel, db_app, admin, make_api):
    credit_sale(owner, products, hotel["id"], crabs=1)
    other = make_api()
    counter_stall(other, db_app, admin, n=2, catalog=products["_catalog"])
    base = f"{CUSTOMERS}/{hotel['id']}/credit"
    for response in (
        other.get(f"{base}/transactions"),
        other.get(f"{base}/statement"),
        repay(other, hotel["id"], 10),
        other.request("PATCH", base, json={"credit_limit": "1"}),
        other.post(
            f"{base}/write-offs",
            {
                "client_txn_id": "0b7d4f1e-0000-4000-8000-000000000003",
                "amount": "1",
                "reason": "Not mine",
            },
        ),
    ):
        assert code(response) == "CUSTOMER_NOT_FOUND", response.get_json()
    assert other.get(RECEIVABLES).get_json()["count"] == 0
    assert balance(owner, hotel["id"]) == "180.00"
