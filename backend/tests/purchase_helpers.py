"""Helpers for supplier, purchase and stock tests."""

from __future__ import annotations

import uuid

import sqlalchemy as sa

from app.extensions import db
from tests.catalog_helpers import create_product, owner_with_stall, seed_catalog
from tests.helpers import Api

SUPPLIERS = "/api/v1/stall/suppliers"
PURCHASES = "/api/v1/stall/purchases"
STOCK = "/api/v1/stall/stock"


def stall_with_products(api: Api, app, admin: Api, n: int = 1, catalog=None) -> dict[str, str]:
    """Owner #n with a stall and three products; returns product key -> public id."""
    catalog = catalog or seed_catalog(admin)
    owner_with_stall(api, app, n)
    return {
        "mathi": create_product(api, catalog["mathi"])["id"],  # KG
        "ayala": create_product(api, catalog["ayala"], size_grade="MEDIUM")["id"],  # KG
        "njandu": create_product(api, catalog["njandu"], sale_unit="PIECE_FIXED")["id"],  # PC
        "_catalog": catalog,
    }


def create_supplier(api: Api, name="Neendakara Harbour Traders", phone="9847300001", **extra):
    response = api.post(
        SUPPLIERS,
        {"name": name, "supplier_type": "AUCTIONEER", "phone": phone, **extra},
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["supplier"]


def purchase_body(items: list[dict], *, supplier=None, supplier_name=None, **extra) -> dict:
    body = {
        "client_txn_id": str(uuid.uuid4()),
        "source_type": "AUCTION",
        "items": items,
        **extra,
    }
    if supplier:
        body["supplier"] = supplier
    else:
        body["supplier_name"] = supplier_name or "Harbour auction"
    return body


def create_purchase(api: Api, items, **extra) -> dict:
    response = api.post(PURCHASES, purchase_body(items, **extra))
    assert response.status_code == 201, response.get_json()
    return response.get_json()["purchase"]


def complete(api: Api, purchase_id: str):
    return api.post(f"{PURCHASES}/{purchase_id}/complete")


def on_hand(api: Api, product_id: str) -> int:
    response = api.get(f"{STOCK}/{product_id}")
    assert response.status_code == 200, response.get_json()
    return response.get_json()["on_hand_qty"]


def count(app, table: str, where: str = "1=1", **params) -> int:
    with app.app_context():
        return db.session.execute(
            sa.text(f"SELECT COUNT(*) FROM {table} WHERE {where}"),  # noqa: S608 - test-only
            params,
        ).scalar_one()


def ledger_consistent(app) -> bool:
    """Nightly reconciliation (DATABASE_DESIGN §8.10): for every product, on-hand equals the
    sum of open batch remainders and the sum of all movements."""
    with app.app_context():
        rows = db.session.execute(
            sa.text(
                "SELECT sl.product_id, sl.on_hand_qty, "
                " (SELECT COALESCE(SUM(remaining_qty), 0) FROM inventory_batches b "
                "   WHERE b.product_id = sl.product_id), "
                " (SELECT COALESCE(SUM(qty_delta), 0) FROM stock_movements m "
                "   WHERE m.product_id = sl.product_id) "
                "FROM stock_levels sl"
            )
        ).all()
    return all(on_hand == batches == moves for _, on_hand, batches, moves in rows)
