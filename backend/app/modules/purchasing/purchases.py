"""Fish purchases (SRS M06/M07).

* A purchase is saved as a DRAFT (no stock effect) and can be edited until it is completed.
* ``complete`` posts stock in ONE transaction: for every line a batch, an ARRIVAL movement
  and a ``stock_levels`` update, then the status becomes COMPLETED. Any failure rolls the
  whole transaction back, so the purchase stays a DRAFT and stock is untouched.
* A completed purchase is immutable. If none of its stock has been used it can be voided
  (PURCHASE_VOID movements reverse it, again in one transaction); otherwise PURCHASE_LOCKED.

Isolation: the stall comes from the server-resolved TenantContext; purchases, products and
suppliers are looked up with ``tenant_id``/``stall_id`` filters, and composite foreign keys
reject cross-stall rows in MySQL.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

from flask import current_app
from sqlalchemy import delete, exists, func, select
from sqlalchemy.exc import IntegrityError

from app.core.errors import ValidationFailed
from app.core.time import utcnow
from app.extensions import db
from app.modules.auth.models import User
from app.modules.catalog.errors import ProductNotFound
from app.modules.catalog.models import Product, StockUnit
from app.modules.catalog.serializers import products_payload, qty_out
from app.modules.inventory import ledger
from app.modules.inventory.models import InventoryBatch
from app.modules.platform.audit import write_audit
from app.modules.purchasing.errors import (
    AmountMismatch,
    ArrivalTimeInvalid,
    DateOutOfRange,
    PurchaseLocked,
    PurchaseNotEditable,
    PurchaseNotFound,
    StockConflict,
    SupplierInactive,
)
from app.modules.purchasing.models import (
    AllocationBasis,
    Purchase,
    PurchaseCharge,
    PurchaseItem,
    PurchaseStatus,
    Supplier,
)
from app.modules.purchasing.suppliers import get_supplier
from app.modules.stalls.models import Stall
from app.modules.stalls.serializers import IST, iso
from app.modules.stalls.services import get_stall
from app.modules.tenancy.access import TenantContext

CENT = Decimal("0.01")
COST_PLACES = Decimal("0.0001")
AMOUNT_TOLERANCE = Decimal("1.00")  # SRS M07: amount = qty x rate, +/- Rs 1


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def today_ist() -> date:
    return datetime.now(UTC).astimezone(IST).date()


def _audit(ctx: TenantContext, actor: User, action: str, purchase: Purchase, **kwargs) -> None:
    write_audit(
        action,
        entity_type="purchase",
        entity_id=purchase.id,
        entity_public_id=purchase.public_id,
        actor_user_id=actor.id,
        actor_role="OWNER" if ctx.is_owner else "EMPLOYEE",
        tenant_id=ctx.tenant_id,
        **kwargs,
    )


def _fields(errors: dict) -> ValidationFailed:
    return ValidationFailed(details={"fields": errors})


# ---------------------------------------------------------------- calculations


def billing_units(quantity: int, stock_unit: str) -> Decimal:
    """kg for gram-stocked products, pieces otherwise (rates are per kg / per piece)."""
    return Decimal(quantity) / 1000 if stock_unit == StockUnit.GRAMS else Decimal(quantity)


def line_price(quantity: int, stock_unit: str, rate, amount) -> tuple[Decimal, Decimal]:
    """Return (rate, amount). Either may be derived from the other (SRS M06-F3)."""
    units = billing_units(quantity, stock_unit)
    if amount is None:
        return rate, money(units * rate)
    if rate is None:
        return money(amount / units), amount
    if abs(money(units * rate) - amount) > AMOUNT_TOLERANCE:
        raise AmountMismatch(details={"expected_amount": f"{money(units * rate):.2f}"})
    return rate, amount


def allocate(total: Decimal, weights: list[int | Decimal]) -> list[Decimal]:
    """Split ``total`` rupees over lines in proportion to ``weights``, to the paisa, so the
    parts always add up exactly (largest-remainder method; ties go to the earlier line)."""
    paise = int((total * 100).to_integral_value())
    if not weights:
        return []
    if sum(weights) == 0:
        weights = [1] * len(weights)
    whole = sum(Fraction(w) for w in weights)
    shares = [Fraction(paise) * Fraction(w) / whole for w in weights]
    floors = [int(s) for s in shares]
    leftover = paise - sum(floors)
    order = sorted(range(len(shares)), key=lambda i: (-(shares[i] - floors[i]), i))
    for i in order[:leftover]:
        floors[i] += 1
    return [Decimal(p) / 100 for p in floors]


def landed_unit_cost(amount: Decimal, charges: Decimal, quantity: int, unit: str) -> Decimal:
    """BR-M07-2: (line amount + allocated charges) ÷ quantity, per kg or per piece."""
    return ((amount + charges) / billing_units(quantity, unit)).quantize(
        COST_PLACES, rounding=ROUND_HALF_UP
    )


# ---------------------------------------------------------------- loading


def _purchase_query(ctx: TenantContext, stall: Stall):
    return select(Purchase).where(
        Purchase.tenant_id == ctx.tenant_id, Purchase.stall_id == stall.id
    )


def get_purchase(ctx: TenantContext, public_id: str, *, lock: bool = False):
    stall = get_stall(ctx)
    query = _purchase_query(ctx, stall).where(Purchase.public_id == public_id)
    if lock:
        query = query.with_for_update()
    purchase = db.session.execute(query).scalar_one_or_none()
    if purchase is None:
        raise PurchaseNotFound()
    return stall, purchase


def _items(purchase: Purchase) -> list[PurchaseItem]:
    return list(
        db.session.execute(
            select(PurchaseItem)
            .where(
                PurchaseItem.purchase_id == purchase.id, PurchaseItem.stall_id == purchase.stall_id
            )
            .order_by(PurchaseItem.line_no)
        ).scalars()
    )


def _charges(purchase: Purchase) -> list[PurchaseCharge]:
    return list(
        db.session.execute(
            select(PurchaseCharge)
            .where(
                PurchaseCharge.purchase_id == purchase.id,
                PurchaseCharge.stall_id == purchase.stall_id,
            )
            .order_by(PurchaseCharge.id)
        ).scalars()
    )


def _products(ctx: TenantContext, stall: Stall, public_ids: list[str]) -> dict[str, Product]:
    rows = db.session.execute(
        select(Product).where(
            Product.public_id.in_(set(public_ids)),
            Product.tenant_id == ctx.tenant_id,
            Product.stall_id == stall.id,
        )
    ).scalars()
    found = {p.public_id: p for p in rows}
    missing = {
        f"items.{i}.product": ["Product not found in your stall."]
        for i, pid in enumerate(public_ids)
        if pid not in found
    }
    if missing:
        raise ProductNotFound(details={"fields": missing})
    return found


# ---------------------------------------------------------------- dates


def _dates(data: dict) -> tuple[date, datetime]:
    """Purchase date: today or up to N days back (IST). Arrival time: not in the future and
    on the purchase date. Returns (business_date, arrived_at as naive UTC)."""
    today = today_ist()
    purchase_date = data.get("purchase_date") or today
    window = current_app.config["PURCHASE_BACKDATE_DAYS"]
    if purchase_date > today or purchase_date < today - timedelta(days=window):
        raise DateOutOfRange(
            details={
                "earliest": (today - timedelta(days=window)).isoformat(),
                "latest": today.isoformat(),
            }
        )
    arrived = data.get("arrived_at")
    if arrived is None:
        if purchase_date == today:
            return purchase_date, utcnow()
        start = datetime.combine(purchase_date, time(0), tzinfo=IST)
        return purchase_date, start.astimezone(UTC).replace(tzinfo=None)
    arrived_utc = arrived.astimezone(UTC).replace(tzinfo=None)
    if arrived_utc > utcnow() + timedelta(minutes=2) or arrived.astimezone(IST).date() != (
        purchase_date
    ):
        raise ArrivalTimeInvalid()
    return purchase_date, arrived_utc


# ---------------------------------------------------------------- write a draft


def _resolve_supplier(ctx: TenantContext, data: dict) -> Supplier | None:
    if not data.get("supplier"):
        return None
    supplier = get_supplier(ctx, data["supplier"])
    if not supplier.is_active:
        raise SupplierInactive()
    return supplier


def _write_body(ctx: TenantContext, stall: Stall, purchase: Purchase, data: dict) -> list[dict]:
    """Validate and (re)write the purchase header, lines and charges with server-computed
    amounts, allocations, landed costs and totals. Returns warnings."""
    supplier = _resolve_supplier(ctx, data)
    business_date, arrived_at = _dates(data)
    products = _products(ctx, stall, [line["product"] for line in data["items"]])

    lines = []
    for i, line in enumerate(data["items"]):
        product = products[line["product"]]
        try:
            rate, amount = line_price(
                line["quantity"], product.stock_unit, line["rate"], line["amount"]
            )
        except AmountMismatch as exc:
            exc.details = {"fields": {f"items.{i}.amount": [exc.message]}, **exc.details}
            raise
        lines.append((line, product, rate, amount))

    all_weighed = all(p.stock_unit == StockUnit.GRAMS for _, p, _, _ in lines)
    basis = data.get("allocation_basis") or (
        AllocationBasis.WEIGHT if all_weighed else AllocationBasis.VALUE
    )
    if basis == AllocationBasis.WEIGHT and not all_weighed:
        raise _fields(
            {
                "allocation_basis": [
                    "Charges can be spread by weight only when every line is weighed. Use VALUE."
                ]
            }
        )
    charges_total = sum((c["amount"] for c in data["charges"]), Decimal("0.00"))
    weights = [
        line["quantity"] if basis == AllocationBasis.WEIGHT else amount
        for line, _, _, amount in lines
    ]
    shares = allocate(charges_total, weights)

    purchase.supplier_id = supplier.id if supplier else None
    purchase.supplier_name_text = None if supplier else data.get("supplier_name")
    purchase.source_type = data["source_type"]
    purchase.business_date = business_date
    purchase.arrived_at = arrived_at
    purchase.supplier_bill_no = data.get("supplier_bill_no")
    purchase.note = data.get("note")
    purchase.allocation_basis = basis
    items_total = sum((amount for _, _, _, amount in lines), Decimal("0.00"))
    purchase.items_amount = items_total
    purchase.charges_amount = charges_total
    purchase.total_amount = items_total + charges_total
    db.session.flush()

    db.session.execute(
        delete(PurchaseItem).where(
            PurchaseItem.purchase_id == purchase.id, PurchaseItem.stall_id == stall.id
        )
    )
    db.session.execute(
        delete(PurchaseCharge).where(
            PurchaseCharge.purchase_id == purchase.id, PurchaseCharge.stall_id == stall.id
        )
    )
    for n, ((line, product, rate, amount), share) in enumerate(
        zip(lines, shares, strict=True), start=1
    ):
        db.session.add(
            PurchaseItem(
                tenant_id=ctx.tenant_id,
                stall_id=stall.id,
                purchase_id=purchase.id,
                product_id=product.id,
                line_no=n,
                quantity=line["quantity"],
                rate=rate,
                amount=amount,
                allocated_charges=share,
                landed_unit_cost=landed_unit_cost(
                    amount, share, line["quantity"], product.stock_unit
                ),
                quality_note=line.get("quality_note"),
            )
        )
    for charge in data["charges"]:
        db.session.add(
            PurchaseCharge(
                tenant_id=ctx.tenant_id,
                stall_id=stall.id,
                purchase_id=purchase.id,
                charge_type=charge["charge_type"],
                description=charge.get("description"),
                amount=charge["amount"],
            )
        )
    db.session.flush()
    # BR-M06-5: receiving stock doesn't activate a product - the user is told instead.
    return [
        {"code": "PRODUCT_INACTIVE", "product": product.public_id}
        for product in {p.id: p for _, p, _, _ in lines}.values()
        if not product.is_active
    ]


def create_purchase(ctx: TenantContext, actor: User, data: dict) -> tuple[dict, bool]:
    """Create a draft (and complete it if ``complete``). Idempotent on ``client_txn_id``:
    a retry returns the purchase created by the first request. Returns (payload, created)."""
    stall = get_stall(ctx)
    existing = db.session.execute(
        _purchase_query(ctx, stall).where(Purchase.client_txn_id == data["client_txn_id"])
    ).scalar_one_or_none()
    if existing is not None:
        return purchase_payload(existing), False

    purchase = Purchase(
        tenant_id=ctx.tenant_id,
        stall_id=stall.id,
        client_txn_id=data["client_txn_id"],
        status=PurchaseStatus.DRAFT,
        created_by=actor.id,
        # placeholders, replaced by _write_body
        source_type=data["source_type"],
        business_date=today_ist(),
        arrived_at=utcnow(),
        allocation_basis=AllocationBasis.VALUE,
        supplier_name_text=data.get("supplier_name") or "-",
    )
    try:
        db.session.add(purchase)
        db.session.flush()
        warnings = _write_body(ctx, stall, purchase, data)
        _audit(
            ctx,
            actor,
            "purchase.created",
            purchase,
            after={"total_amount": f"{purchase.total_amount:.2f}", "items": len(data["items"])},
        )
        if data["complete"]:
            _post_stock(ctx, actor, stall, purchase)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        existing = db.session.execute(
            _purchase_query(ctx, stall).where(Purchase.client_txn_id == data["client_txn_id"])
        ).scalar_one_or_none()
        if existing is not None:  # a concurrent retry won the race
            return purchase_payload(existing), False
        raise
    except Exception:
        db.session.rollback()
        raise
    return purchase_payload(purchase, warnings=warnings), True


def update_purchase(ctx: TenantContext, actor: User, public_id: str, data: dict) -> dict:
    stall, purchase = get_purchase(ctx, public_id, lock=True)
    if purchase.status != PurchaseStatus.DRAFT:
        raise PurchaseNotEditable(details={"status": purchase.status})
    try:
        warnings = _write_body(ctx, stall, purchase, data)
        _audit(
            ctx,
            actor,
            "purchase.updated",
            purchase,
            after={"total_amount": f"{purchase.total_amount:.2f}", "items": len(data["items"])},
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return purchase_payload(purchase, warnings=warnings)


# ---------------------------------------------------------------- complete / void / cancel


def _post_stock(ctx: TenantContext, actor: User, stall: Stall, purchase: Purchase) -> None:
    """Create batches + ARRIVAL movements + stock levels for every line. No commit."""
    items = _items(purchase)
    if not items:
        raise ValidationFailed(details={"fields": {"items": ["Add at least one line."]}})
    _dates({"purchase_date": purchase.business_date})  # the draft may have aged out
    try:
        for item in items:
            ledger.receive_purchase_item(
                ledger.Receipt(
                    tenant_id=ctx.tenant_id,
                    stall_id=stall.id,
                    product_id=item.product_id,
                    purchase_item_id=item.id,
                    quantity=item.quantity,
                    unit_cost=item.landed_unit_cost,
                    arrived_at=purchase.arrived_at,
                    business_date=purchase.business_date,
                    actor_id=actor.id,
                )
            )
    except ledger.StockPostingError as exc:
        raise StockConflict() from exc
    purchase.status = PurchaseStatus.COMPLETED
    purchase.completed_at = utcnow()
    purchase.completed_by = actor.id
    _audit(
        ctx,
        actor,
        "purchase.completed",
        purchase,
        after={"total_amount": f"{purchase.total_amount:.2f}", "batches": len(items)},
    )
    db.session.flush()


def complete_purchase(ctx: TenantContext, actor: User, public_id: str) -> dict:
    """Idempotent: completing an already completed purchase changes nothing."""
    stall, purchase = get_purchase(ctx, public_id, lock=True)
    if purchase.status == PurchaseStatus.COMPLETED:
        db.session.rollback()
        return purchase_payload(purchase)
    if purchase.status != PurchaseStatus.DRAFT:
        raise PurchaseNotEditable(details={"status": purchase.status})
    try:
        _post_stock(ctx, actor, stall, purchase)
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        raise StockConflict() from exc
    except Exception:
        db.session.rollback()
        raise
    return purchase_payload(purchase)


def cancel_purchase(ctx: TenantContext, actor: User, public_id: str) -> dict:
    _, purchase = get_purchase(ctx, public_id, lock=True)
    if purchase.status == PurchaseStatus.CANCELLED:
        return purchase_payload(purchase)
    if purchase.status != PurchaseStatus.DRAFT:
        raise PurchaseNotEditable(details={"status": purchase.status})
    purchase.status = PurchaseStatus.CANCELLED
    _audit(ctx, actor, "purchase.cancelled", purchase)
    db.session.commit()
    return purchase_payload(purchase)


def void_purchase(ctx: TenantContext, actor: User, public_id: str, reason: str) -> dict:
    _, purchase = get_purchase(ctx, public_id, lock=True)
    if purchase.status == PurchaseStatus.VOID:
        return purchase_payload(purchase)
    if purchase.status != PurchaseStatus.COMPLETED:
        raise PurchaseNotEditable(
            "Only completed purchases can be voided. Cancel a draft.",
            details={"status": purchase.status},
        )
    items = _items(purchase)
    if not ledger.batches_untouched([i.id for i in items]):
        raise PurchaseLocked()
    try:
        for item in items:
            ledger.void_purchase_item(
                purchase_item_id=item.id, actor_id=actor.id, business_date=today_ist()
            )
        purchase.status = PurchaseStatus.VOID
        purchase.void_reason = reason
        purchase.voided_at = utcnow()
        purchase.voided_by = actor.id
        _audit(
            ctx,
            actor,
            "purchase.voided",
            purchase,
            reason=reason,
            after={"total_amount": f"{purchase.total_amount:.2f}"},
        )
        db.session.commit()
    except ledger.StockPostingError as exc:
        db.session.rollback()
        raise PurchaseLocked() from exc
    except Exception:
        db.session.rollback()
        raise
    return purchase_payload(purchase)


# ---------------------------------------------------------------- read


def _supplier_brief(purchase: Purchase, suppliers: dict[int, Supplier]) -> dict:
    if purchase.supplier_id:
        s = suppliers[purchase.supplier_id]
        return {"id": s.public_id, "name": s.name, "supplier_type": s.supplier_type}
    return {"id": None, "name": purchase.supplier_name_text, "supplier_type": None}


def _suppliers_for(purchases: list[Purchase]) -> dict[int, Supplier]:
    ids = {p.supplier_id for p in purchases if p.supplier_id}
    if not ids:
        return {}
    return {
        s.id: s for s in db.session.execute(select(Supplier).where(Supplier.id.in_(ids))).scalars()
    }


def _header(purchase: Purchase, suppliers: dict[int, Supplier]) -> dict:
    return {
        "id": purchase.public_id,
        "status": purchase.status,
        "supplier": _supplier_brief(purchase, suppliers),
        "source_type": purchase.source_type,
        "purchase_date": purchase.business_date.isoformat(),
        "arrived_at": iso(purchase.arrived_at),
        "supplier_bill_no": purchase.supplier_bill_no,
        "totals": {
            "items_amount": f"{purchase.items_amount:.2f}",
            "charges_amount": f"{purchase.charges_amount:.2f}",
            "total_amount": f"{purchase.total_amount:.2f}",
        },
        "completed_at": iso(purchase.completed_at),
        "voided_at": iso(purchase.voided_at),
        "void_reason": purchase.void_reason,
        "created_at": iso(purchase.created_at),
    }


def purchase_payload(purchase: Purchase, *, warnings: list[dict] | None = None) -> dict:
    items = _items(purchase)
    products = (
        {
            p.id: p
            for p in db.session.execute(
                select(Product).where(Product.id.in_({i.product_id for i in items}))
            ).scalars()
        }
        if items
        else {}
    )
    names = {p["id"]: p for p in products_payload(list(products.values()))}
    batches = (
        {
            b.purchase_item_id: b
            for b in db.session.execute(
                select(InventoryBatch).where(
                    InventoryBatch.purchase_item_id.in_([i.id for i in items])
                )
            ).scalars()
        }
        if items
        else {}
    )
    out = _header(purchase, _suppliers_for([purchase]))
    lines = []
    for item in items:
        product = products[item.product_id]
        unit = product.stock_unit
        batch = batches.get(item.id)
        lines.append(
            {
                "line_no": item.line_no,
                "product": {
                    "id": product.public_id,
                    "display_name": names[product.public_id]["display_name"],
                    "is_active": product.is_active,
                },
                "stock_unit": unit,
                "quantity": item.quantity,
                "quantity_display": qty_out(item.quantity, unit),
                "rate": f"{item.rate:.2f}",
                "rate_unit": "PER_KG" if unit == StockUnit.GRAMS else "PER_PIECE",
                "amount": f"{item.amount:.2f}",
                "allocated_charges": f"{item.allocated_charges:.2f}",
                "landed_unit_cost": None
                if item.landed_unit_cost is None
                else f"{item.landed_unit_cost:.4f}",
                "quality_note": item.quality_note,
                "batch": None
                if batch is None
                else {
                    "id": batch.public_id,
                    "status": batch.status,
                    "received_qty": batch.received_qty,
                    "remaining_qty": batch.remaining_qty,
                },
            }
        )
    out.update(
        {
            "allocation_basis": purchase.allocation_basis,
            "note": purchase.note,
            "items": lines,
            "charges": [
                {
                    "charge_type": c.charge_type,
                    "description": c.description,
                    "amount": f"{c.amount:.2f}",
                }
                for c in _charges(purchase)
            ],
            "warnings": warnings or [],
        }
    )
    return out


def list_purchases(ctx: TenantContext, query: dict, *, supplier: Supplier | None = None) -> dict:
    stall = get_stall(ctx)
    stmt = _purchase_query(ctx, stall)
    if supplier is not None:
        stmt = stmt.where(Purchase.supplier_id == supplier.id)
    elif query.get("supplier"):
        stmt = stmt.where(Purchase.supplier_id == get_supplier(ctx, query["supplier"]).id)
    if query.get("status"):
        stmt = stmt.where(Purchase.status == query["status"])
    if query.get("date_from"):
        stmt = stmt.where(Purchase.business_date >= query["date_from"])
    if query.get("date_to"):
        stmt = stmt.where(Purchase.business_date <= query["date_to"])
    if query.get("product"):
        stmt = stmt.where(
            exists().where(
                PurchaseItem.purchase_id == Purchase.id,
                PurchaseItem.stall_id == stall.id,
                PurchaseItem.product_id
                == select(Product.id)
                .where(
                    Product.public_id == query["product"],
                    Product.stall_id == stall.id,
                )
                .scalar_subquery(),
            )
        )
    stmt = stmt.order_by(Purchase.business_date.desc(), Purchase.id.desc())
    rows = list(
        db.session.execute(stmt.limit(query["limit"] + 1).offset(query["offset"])).scalars()
    )
    page = rows[: query["limit"]]
    suppliers = _suppliers_for(page)
    counts = (
        dict(
            db.session.execute(
                select(PurchaseItem.purchase_id, func.count(PurchaseItem.id))
                .where(PurchaseItem.purchase_id.in_([p.id for p in page]))
                .group_by(PurchaseItem.purchase_id)
            ).all()
        )
        if page
        else {}
    )
    return {
        "purchases": [{**_header(p, suppliers), "item_count": counts.get(p.id, 0)} for p in page],
        "has_more": len(rows) > query["limit"],
    }


def supplier_products(ctx: TenantContext, supplier: Supplier) -> list[dict]:
    """Quantities and amounts bought from a supplier, per product (completed purchases)."""
    stall = get_stall(ctx)
    rows = db.session.execute(
        select(
            PurchaseItem.product_id,
            func.sum(PurchaseItem.quantity),
            func.sum(PurchaseItem.amount),
            func.count(PurchaseItem.id),
        )
        .join(
            Purchase,
            (Purchase.id == PurchaseItem.purchase_id)
            & (Purchase.stall_id == PurchaseItem.stall_id),
        )
        .where(
            Purchase.supplier_id == supplier.id,
            Purchase.tenant_id == ctx.tenant_id,
            Purchase.stall_id == stall.id,
            Purchase.status == PurchaseStatus.COMPLETED,
        )
        .group_by(PurchaseItem.product_id)
    ).all()
    if not rows:
        return []
    products = {
        p.id: p
        for p in db.session.execute(
            select(Product).where(Product.id.in_([r[0] for r in rows]))
        ).scalars()
    }
    names = {p["id"]: p["display_name"] for p in products_payload(list(products.values()))}
    out = []
    for product_id, qty, amount, lines in rows:
        product = products[product_id]
        out.append(
            {
                "product": {"id": product.public_id, "display_name": names[product.public_id]},
                "stock_unit": product.stock_unit,
                "quantity": int(qty),
                "quantity_display": qty_out(int(qty), product.stock_unit),
                "amount": f"{amount:.2f}",
                "lines": lines,
            }
        )
    return sorted(out, key=lambda r: r["product"]["display_name"]["en"])
