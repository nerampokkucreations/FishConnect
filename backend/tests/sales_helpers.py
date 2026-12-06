"""Helpers for customer, walk-in sale and credit tests. Preparation styles, products,
prices and stock are all entered through the API as test data."""

from __future__ import annotations

import uuid

from tests.helpers import Api
from tests.inventory_helpers import receive
from tests.purchase_helpers import stall_with_products

SALES = "/api/v1/stall/sales"
CUSTOMERS = "/api/v1/stall/customers"
RECEIVABLES = "/api/v1/stall/credit/accounts"
STYLES_ADMIN = "/api/v1/admin/catalog/preparation-styles"
PRODUCTS = "/api/v1/stall/products"
PRICES = "/api/v1/stall/prices"


def ensure_styles(admin: Api) -> None:
    """Whole fish and Cleaned (master data, super admin). Safe to call twice."""
    for body in (
        {"code": "WHOLE", "name_en": "Whole fish", "name_ml": "മുഴുവൻ", "is_whole": True},
        {
            "code": "CLEANED",
            "name_en": "Cleaned",
            "name_ml": "വൃത്തിയാക്കിയത്",
            "default_yield_pct": "70",
        },
    ):
        response = admin.post(STYLES_ADMIN, body)
        assert response.status_code in (201, 409), response.get_json()


def counter_stall(api: Api, app, admin: Api, n: int = 1, catalog=None) -> dict:
    """Owner #n with Mathi (KG, Rs 160/kg, whole or cleaned at Rs 20/kg), Ayala (KG,
    Rs 300/kg) and Njandu (PIECE_FIXED, Rs 180), published today, with 10 kg Mathi,
    5 kg Ayala and 12 Njandu in stock."""
    ensure_styles(admin)
    products = stall_with_products(api, app, admin, n, catalog)
    response = api.put(
        f"{PRODUCTS}/{products['mathi']}/preparations",
        {
            "options": [
                {"style": "WHOLE", "charge_type": "NONE", "is_default": True},
                {"style": "CLEANED", "charge_type": "PER_KG_GROSS", "charge_amount": "20"},
            ]
        },
    )
    assert response.status_code == 200, response.get_json()
    response = api.post(
        PRICES,
        {
            "items": [
                {"product": products["mathi"], "unit_price": "160"},
                {"product": products["ayala"], "unit_price": "300"},
                {"product": products["njandu"], "unit_price": "180"},
            ]
        },
    )
    assert response.status_code == 200, response.get_json()
    receive(
        api,
        [
            (products["mathi"], 10_000, "100"),
            (products["ayala"], 5_000, "200"),
            (products["njandu"], 12, "45"),
        ],
    )
    return products


def line(product: str, quantity: int, **extra) -> dict:
    return {"product": product, "quantity": quantity, **extra}


def pay(method: str, amount, **extra) -> dict:
    return {"method": method, "amount": str(amount), **extra}


def sell(api: Api, lines: list[dict], payments: list[dict], **extra):
    body = {
        "client_txn_id": extra.pop("client_txn_id", None) or str(uuid.uuid4()),
        "lines": lines,
        "payments": payments,
        **extra,
    }
    return api.post(SALES, body)


def add_customer(api: Api, name="Hotel Sagara", phone="9847012345", **extra) -> dict:
    response = api.post(CUSTOMERS, {"name": name, "phone": phone, **extra})
    assert response.status_code == 201, response.get_json()
    return response.get_json()["customer"]


def enable_credit(api: Api, customer_id: str, limit="20000", cycle="WEEKLY", **extra):
    return api.post(
        f"{CUSTOMERS}/{customer_id}/credit",
        {"credit_limit": limit, "settlement_cycle": cycle, **extra},
    )


def repay(api: Api, customer_id: str, amount, method="CASH", **extra):
    return api.post(
        f"{CUSTOMERS}/{customer_id}/credit/repayments",
        {
            "client_txn_id": extra.pop("client_txn_id", None) or str(uuid.uuid4()),
            "amount": str(amount),
            "method": method,
            **extra,
        },
    )
