"""Helpers for stock, adjustment, wastage and reservation tests."""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass

import sqlalchemy as sa

from app.extensions import db
from app.modules.inventory import ledger
from app.modules.inventory.common import today_ist
from tests.helpers import Api
from tests.purchase_helpers import STOCK, complete, create_purchase

ADJUSTMENTS = f"{STOCK}/adjustments"
WASTAGE = f"{STOCK}/wastage"
MOVEMENTS = f"{STOCK}/movements"
BATCHES = f"{STOCK}/batches"
SUMMARY = f"{STOCK}/daily-summary"
ALERTS = f"{STOCK}/alerts"
RESERVATIONS = f"{STOCK}/reservations"


def receive(api: Api, lines: list[tuple[str, int, str]], **extra) -> dict:
    """Complete a purchase of (product id, quantity, rate) lines; returns the purchase."""
    purchase = create_purchase(
        api,
        [{"product": p, "quantity": q, "rate": rate} for p, q, rate in lines],
        **extra,
    )
    response = complete(api, purchase["id"])
    assert response.status_code == 200, response.get_json()
    return response.get_json()["purchase"]


def adjust(api: Api, product: str, direction: str, quantity, reason="COUNT_CORRECTION", **extra):
    body = {
        "client_txn_id": str(uuid.uuid4()),
        "product": product,
        "direction": direction,
        "quantity": quantity,
        "reason_code": reason,
        **extra,
    }
    return api.post(ADJUSTMENTS, body)


def waste(api: Api, product: str, quantity, reason="SPOILED", loss_type="WASTAGE", **extra):
    body = {
        "client_txn_id": str(uuid.uuid4()),
        "product": product,
        "loss_type": loss_type,
        "quantity": quantity,
        "reason_code": reason,
        **extra,
    }
    return api.post(WASTAGE, body)


def stock_of(api: Api, product: str) -> dict:
    response = api.get(f"{STOCK}/{product}")
    assert response.status_code == 200, response.get_json()
    return response.get_json()


@dataclass(frozen=True)
class Ids:
    tenant_id: int
    stall_id: int
    product_id: int
    actor_id: int

    def posting(self) -> ledger.Posting:
        return ledger.Posting(
            tenant_id=self.tenant_id,
            stall_id=self.stall_id,
            product_id=self.product_id,
            actor_id=self.actor_id,
            business_date=today_ist(),
        )


def ids(app, product_public_id: str, owner_email: str = "owner1@example.com") -> Ids:
    """Internal ids for service-level tests (never sent by an API client)."""
    with app.app_context():
        row = db.session.execute(
            sa.text("SELECT tenant_id, stall_id, id FROM products WHERE public_id = :p"),
            {"p": product_public_id},
        ).one()
        actor = db.session.execute(
            sa.text("SELECT id FROM users WHERE email = :e"), {"e": owner_email}
        ).scalar_one()
    return Ids(row[0], row[1], row[2], actor)


def level(app, product_id: int) -> dict:
    with app.app_context():
        row = db.session.execute(
            sa.text(
                "SELECT on_hand_qty, reserved_qty, online_buffer_qty, is_sold_out_online "
                "FROM stock_levels WHERE product_id = :p"
            ),
            {"p": product_id},
        ).one_or_none()
    if row is None:
        return {"on_hand": 0, "reserved": 0, "buffer": 0, "sold_out": False}
    return {"on_hand": row[0], "reserved": row[1], "buffer": row[2], "sold_out": bool(row[3])}


def fully_reconciled(app) -> bool:
    """DATABASE_DESIGN §8.10 must return zero rows: on-hand = open batch remainders = sum
    of movements, reserved = sum of ACTIVE reservations, and nothing is negative."""
    with app.app_context():
        bad = db.session.execute(
            sa.text(
                "SELECT sl.product_id FROM stock_levels sl "
                "LEFT JOIN (SELECT product_id, SUM(remaining_qty) r FROM inventory_batches "
                "  GROUP BY product_id) b ON b.product_id = sl.product_id "
                "LEFT JOIN (SELECT product_id, SUM(qty_delta) n FROM stock_movements "
                "  GROUP BY product_id) m ON m.product_id = sl.product_id "
                "LEFT JOIN (SELECT product_id, SUM(qty) a FROM stock_reservations "
                "  WHERE status = 'ACTIVE' GROUP BY product_id) r "
                "  ON r.product_id = sl.product_id "
                "WHERE sl.on_hand_qty <> IFNULL(b.r, 0) OR sl.on_hand_qty <> IFNULL(m.n, 0) "
                "   OR sl.reserved_qty <> IFNULL(r.a, 0) OR sl.on_hand_qty < 0"
            )
        ).all()
        negative_batches = db.session.execute(
            sa.text("SELECT COUNT(*) FROM inventory_batches WHERE remaining_qty < 0")
        ).scalar_one()
    return not bad and negative_batches == 0


def run_concurrently(app, n: int, fn, timeout: float = 120):
    """Run fn(i) in n threads that start together, each with its own app context and
    database session/connection. Returns [("ok", value) | ("err", exception)]."""
    barrier = threading.Barrier(n)
    results: list = [None] * n

    def worker(i: int) -> None:
        with app.app_context():
            try:
                barrier.wait(timeout=30)
                results[i] = ("ok", fn(i))
            except Exception as exc:
                db.session.rollback()
                results[i] = ("err", exc)
            finally:
                db.session.remove()

    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(n)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout)
    assert all(not t.is_alive() for t in threads), "a worker hung (deadlock?)"
    return results
