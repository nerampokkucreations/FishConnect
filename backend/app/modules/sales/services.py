"""Walk-in sales (SRS M11).

A sale is one atomic transaction: the sale and its lines, the stock taken (SALE_WALKIN,
FIFO), any missing stock added (design D2), the payments, the credit ledger entry and the
gapless receipt number are saved together or not at all.

Rules:
* Line = actual quantity x applied price + preparation charge, no estimate (BR-M11-1).
  The current price is used even if not confirmed today, with a warning (BR-M11-2).
* A price below today's price or a bill discount needs ``walkin.price_override`` and a
  reason; above WALKIN_DISCOUNT_OWNER_PCT only the owner may give it (BR-M11-4). A price
  above today's price is refused: change the price board instead.
* Payments must add up to the rounded total exactly; the part not paid in cash, UPI or
  bank goes on the customer's credit (BR-M11-5, M14-F2).
* Stock never goes negative (design D2): a sale bigger than system stock is refused with
  INSUFFICIENT_STOCK unless ``add_missing_stock`` is set, which first posts the shortfall
  as an UNRECORDED_ARRIVAL batch, flagged for owner review.
* ``client_txn_id`` makes a repeat return the original sale (BR-M11-8, AC-M11-4).
* Voids: same business day, ``sales.void`` and a reason; stock, payments and credit are
  reversed and the receipt keeps its number, marked VOID (BR-M11-6, AC-M11-5).

Lock order (DATABASE_DESIGN §6.4): stock levels in ascending product id, then the
customer's credit account, then the receipt sequence (taken last).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from flask import current_app
from sqlalchemy import func, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.exc import IntegrityError

from app.core.errors import Forbidden, ValidationFailed
from app.core.time import utcnow
from app.extensions import db
from app.modules.auth.models import User
from app.modules.catalog.errors import ProductNotFound
from app.modules.catalog.models import Product, SaleUnit
from app.modules.catalog.serializers import products_payload, qty_out
from app.modules.customers import credit
from app.modules.customers.models import StallCustomer
from app.modules.customers.services import customer_brief, iso, resolve_for_sale
from app.modules.inventory import ledger
from app.modules.inventory.common import audit, money_out, today_ist, users_brief
from app.modules.inventory.errors import IdempotencyKeyReused, InsufficientStock, StockConflict
from app.modules.inventory.models import BatchOrigin, MovementType
from app.modules.inventory.tx import atomic
from app.modules.pricing import preparations, prices
from app.modules.pricing.models import ChargeType
from app.modules.sales import billing
from app.modules.sales.errors import (
    OverrideNotPermitted,
    PaymentMismatch,
    ProductNotSoldWalkin,
    SaleAlreadyVoided,
    SaleNotFound,
    UnrecordedStockNotPermitted,
    VoidWindowClosed,
)
from app.modules.sales.models import (
    DocumentSequence,
    Payment,
    PaymentMethod,
    PaymentStatus,
    SaleStatus,
    WalkinSale,
    WalkinSaleItem,
)
from app.modules.stalls.models import Stall
from app.modules.stalls.services import get_stall
from app.modules.tenancy.access import TenantContext

ZERO = Decimal("0.00")
WALKIN = "WALKIN"


# ---------------------------------------------------------------- helpers


def _request_hash(data: dict) -> str:
    canonical = json.dumps(data, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _can_override(ctx: TenantContext) -> bool:
    return ctx.is_owner or "walkin.price_override" in ctx.permissions


def _owner_pct() -> Decimal:
    return Decimal(current_app.config["WALKIN_DISCOUNT_OWNER_PCT"])


def _check_discount(ctx: TenantContext, pct: Decimal, where: dict) -> None:
    if not _can_override(ctx):
        raise OverrideNotPermitted(
            details={**where, "required_permission": "walkin.price_override"}
        )
    if pct > _owner_pct() and not ctx.is_owner:
        raise OverrideNotPermitted(
            "Only the owner can give a discount this large.",
            details={
                **where,
                "discount_pct": f"{pct:.2f}",
                "owner_only_above_pct": f"{_owner_pct():.0f}",
            },
        )


def _invalid(field: str, message: str) -> ValidationFailed:
    return ValidationFailed(details={"fields": {field: [message]}})


def next_receipt_number(stall_id: int, day) -> str:
    """Gapless per stall and financial year (DATABASE_DESIGN §8.9). Rolled back with the
    sale if anything later fails."""
    period = billing.financial_year(day)
    key = {"scope_type": "STALL", "scope_id": stall_id, "doc_type": WALKIN, "period_key": period}
    db.session.execute(
        mysql_insert(DocumentSequence).values(**key, last_no=0).prefix_with("IGNORE")
    )
    seq = db.session.execute(
        select(DocumentSequence)
        .filter_by(**key)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    seq.last_no += 1
    db.session.flush()
    return billing.receipt_number(period, seq.last_no)


def _products(stall: Stall, public_ids: list[str]) -> dict[str, Product]:
    found = {
        p.public_id: p
        for p in db.session.execute(
            select(Product).where(
                Product.tenant_id == stall.tenant_id,
                Product.stall_id == stall.id,
                Product.public_id.in_(public_ids),
            )
        ).scalars()
    }
    missing = sorted(set(public_ids) - set(found))
    if missing:
        raise ProductNotFound(details={"products": missing})
    return found


# ---------------------------------------------------------------- pricing the lines


def _price_lines(ctx: TenantContext, actor: User, products: dict, lines: list[dict]):
    """Validate and price every line; returns (priced lines, warnings)."""
    names = {p["id"]: p for p in products_payload(list(products.values()))}
    priced, warnings = [], []
    for index, line in enumerate(lines):
        product = products[line["product"]]
        where = {"line": index, "product": product.public_id}
        if not product.is_active or not product.sell_walkin:
            raise ProductNotSoldWalkin(details=where)
        prep, option, style = preparations.resolve_terms(
            product, line["preparation"], channel=WALKIN
        )
        terms = prices.price_terms(product, prep)
        if not prices.is_published_today(product):
            warnings.append({"line": index, "code": "PRICE_NOT_CONFIRMED_TODAY"})
        weighed = product.sale_unit in (SaleUnit.KG, SaleUnit.PIECE_WEIGHED)
        if not weighed and line.get("net_weight_g") is not None:
            raise _invalid(
                f"lines.{index}.net_weight_g", "Only weighed products have a net weight."
            )
        pieces = line.get("pieces")
        if (
            product.sale_unit == SaleUnit.PIECE_WEIGHED
            and prep.charge_type == ChargeType.PER_PIECE
            and pieces is None
        ):
            raise _invalid(f"lines.{index}.pieces", "Enter the number of pieces.")
        list_price = terms.unit_price
        unit_price = line.get("unit_price") or list_price
        override_by = override_reason = None
        if unit_price != list_price:
            if unit_price > list_price:
                raise _invalid(
                    f"lines.{index}.unit_price",
                    f"Can't be above today's price ({list_price:.2f}). Update the price board.",
                )
            pct = billing.discount_pct(list_price, unit_price)
            _check_discount(ctx, pct, {**where, "list_price": money_out(list_price)})
            if not line.get("override_reason"):
                raise _invalid(f"lines.{index}.override_reason", "Give a reason for the price.")
            override_by, override_reason = actor.id, line["override_reason"]
        amounts = billing.walkin_line(
            sale_unit=product.sale_unit,
            billing_basis=product.billing_basis,
            unit_price=unit_price,
            prep=prep,
            quantity=line["quantity"],
            net_g=line.get("net_weight_g"),
            pieces=pieces,
        )
        payload = names[product.public_id]
        priced.append(
            {
                "index": index,
                "product": product,
                "line": line,
                "amounts": amounts,
                "prep": prep,
                "option": option,
                "style": style,
                "price_id": terms.price_id,
                "list_price": list_price,
                "unit_price": unit_price,
                "override_by": override_by,
                "override_reason": override_reason,
                "name": {
                    "display_name": payload["display_name"],
                    "grade_label": payload["grade_label"],
                },
            }
        )
    return priced, warnings


def _check_payments(
    ctx: TenantContext, data: dict, total: Decimal, customer: StallCustomer | None
) -> tuple[list[dict], Decimal, Decimal]:
    paid = sum((p["amount"] for p in data["payments"]), ZERO)
    if paid != total:
        raise PaymentMismatch(
            details={
                "total": money_out(total),
                "paid": money_out(paid),
                "difference": money_out(total - paid),
            }
        )
    on_credit = sum(
        (p["amount"] for p in data["payments"] if p["method"] == PaymentMethod.CREDIT), ZERO
    )
    if on_credit and not (ctx.is_owner or "credit.sell" in ctx.permissions):
        raise Forbidden(details={"required_permissions": ["credit.sell"]})
    if on_credit and customer is None:
        raise _invalid("customer", "Choose the customer for a credit sale.")
    money = [p for p in data["payments"] if p["method"] != PaymentMethod.CREDIT]
    return money, total - on_credit, on_credit


# ---------------------------------------------------------------- create


def create_sale(ctx: TenantContext, actor: User, data: dict) -> tuple[dict, bool]:
    stall = get_stall(ctx)
    request_hash = _request_hash(data)

    def existing() -> WalkinSale | None:
        return db.session.execute(
            select(WalkinSale).where(
                WalkinSale.stall_id == stall.id,
                WalkinSale.client_txn_id == data["client_txn_id"],
            )
        ).scalar_one_or_none()

    def replay(found: WalkinSale):
        if found.request_hash != request_hash:
            raise IdempotencyKeyReused()
        return {**sale_payload(found), "duplicate": True, "warnings": []}, False

    found = existing()
    if found is not None:
        return replay(found)

    def work() -> dict:
        customer = resolve_for_sale(stall, data["customer"]) if data.get("customer") else None
        products = _products(stall, list({line["product"] for line in data["lines"]}))
        priced, warnings = _price_lines(ctx, actor, products, data["lines"])
        subtotal = sum((p["amounts"].line_amount for p in priced), ZERO)
        discount = data["discount_amount"]
        if discount:
            if discount > subtotal:
                raise _invalid("discount_amount", "Can't be more than the bill.")
            _check_discount(
                ctx, billing.discount_pct(subtotal, subtotal - discount), {"bill": True}
            )
        totals = billing.sale_totals([p["amounts"] for p in priced], discount)
        money, paid, on_credit = _check_payments(ctx, data, totals.total_amount, customer)
        change = sum(
            (p["tendered"] - p["amount"] for p in money if p.get("tendered") is not None), ZERO
        )
        now = utcnow()
        day = today_ist()
        sale = WalkinSale(
            tenant_id=ctx.tenant_id,
            stall_id=stall.id,
            stall_customer_id=customer.id if customer else None,
            status=SaleStatus.COMPLETED,
            items_amount=totals.items_amount,
            prep_amount=totals.prep_amount,
            discount_amount=totals.discount_amount,
            discount_reason=data.get("discount_reason") if discount else None,
            discount_by=actor.id if discount else None,
            rounding_amount=totals.rounding_amount,
            total_amount=totals.total_amount,
            paid_amount=paid,
            credit_amount=on_credit,
            change_given=change,
            note=data.get("note"),
            business_date=day,
            client_txn_id=data["client_txn_id"],
            request_hash=request_hash,
            created_by=actor.id,
        )
        db.session.add(sale)
        db.session.flush()
        items = []
        for p in priced:
            a = p["amounts"]
            item = WalkinSaleItem(
                tenant_id=ctx.tenant_id,
                stall_id=stall.id,
                walkin_sale_id=sale.id,
                line_no=p["index"] + 1,
                product_id=p["product"].id,
                product_preparation_id=p["option"].id if p["option"] else None,
                product_price_id=p["price_id"],
                product_name_snapshot=p["name"],
                preparation_code=p["prep"].style_code,
                sale_unit=p["product"].sale_unit,
                billing_basis=p["product"].billing_basis,
                stock_unit=p["product"].stock_unit,
                quantity=a.quantity,
                pieces=a.pieces if p["product"].sale_unit == SaleUnit.PIECE_WEIGHED else None,
                actual_net_g=a.net_g,
                billed_qty=a.billed_qty,
                list_unit_price=p["list_price"],
                unit_price=p["unit_price"],
                price_override_by=p["override_by"],
                price_override_reason=p["override_reason"],
                prep_charge_type=p["prep"].charge_type,
                prep_charge_amount=p["prep"].charge_amount,
                item_amount=a.item_amount,
                prep_amount=a.prep_amount,
                line_amount=a.line_amount,
                note=p["line"].get("note"),
            )
            db.session.add(item)
            items.append((p["product"], item))
        db.session.flush()

        _take_stock(ctx, actor, stall, sale, items, data["add_missing_stock"], day, now)

        for p in money:
            db.session.add(
                Payment(
                    tenant_id=ctx.tenant_id,
                    stall_id=stall.id,
                    walkin_sale_id=sale.id,
                    method=p["method"],
                    amount=p["amount"],
                    tendered_amount=p.get("tendered"),
                    upi_utr=p.get("upi_utr"),
                    reference=p.get("reference"),
                    status=PaymentStatus.RECORDED,
                    received_by=actor.id,
                    received_at=now,
                    business_date=day,
                    client_txn_id=str(uuid.uuid5(uuid.UUID(data["client_txn_id"]), p["method"])),
                )
            )
        if on_credit:
            credit.charge_sale(
                ctx,
                actor,
                customer,
                sale,
                on_credit,
                override_reason=data.get("credit_override_reason"),
            )
        sale.receipt_number = next_receipt_number(stall.id, day)
        db.session.flush()
        overrides = [p for p in priced if p["override_by"]]
        audit(
            ctx,
            actor,
            "sale.created",
            "walkin_sale",
            sale,
            after={
                "receipt_number": sale.receipt_number,
                "total": money_out(sale.total_amount),
                "paid": money_out(paid),
                "credit": money_out(on_credit),
                "customer": customer.public_id if customer else None,
            },
        )
        if overrides or discount:
            audit(
                ctx,
                actor,
                "sale.discount_given",
                "walkin_sale",
                sale,
                reason=data.get("discount_reason"),
                after={
                    "bill_discount": money_out(totals.discount_amount),
                    "price_overrides": [
                        {
                            "line": p["index"] + 1,
                            "product": p["product"].public_id,
                            "list_price": money_out(p["list_price"]),
                            "unit_price": money_out(p["unit_price"]),
                            "reason": p["override_reason"],
                        }
                        for p in overrides
                    ],
                },
            )
        return {**sale_payload(sale), "duplicate": False, "warnings": warnings}

    try:
        return atomic(work), True
    except ledger.InsufficientStockError as exc:  # stock moved since the check
        raise InsufficientStock(details={"requested_qty": exc.requested}) from exc
    except ledger.StockPostingError as exc:
        raise StockConflict() from exc
    except IntegrityError:
        found = existing()  # a concurrent repeat of this sale won the race
        if found is not None:
            return replay(found)
        raise StockConflict() from None


def _take_stock(
    ctx: TenantContext,
    actor: User,
    stall: Stall,
    sale: WalkinSale,
    items: list[tuple[Product, WalkinSaleItem]],
    add_missing: bool,
    day,
    now: datetime,
) -> None:
    """Lock each product's stock (ascending id), add missing stock if asked and allowed,
    then take every line FIFO (SALE_WALKIN, gross quantity, AC-M11-2)."""
    by_product: dict[int, list[WalkinSaleItem]] = defaultdict(list)
    products: dict[int, Product] = {}
    for product, item in items:
        by_product[product.id].append(item)
        products[product.id] = product
    levels, shortfalls = {}, []
    for pid in sorted(by_product):
        level = ledger.lock_level(ctx.tenant_id, stall.id, pid)
        levels[pid] = level
        need = sum(i.quantity for i in by_product[pid])
        if level.on_hand_qty < need:
            product = products[pid]
            shortfalls.append(
                {
                    "product": product.public_id,
                    "stock_unit": product.stock_unit,
                    "available_qty": level.on_hand_qty,
                    "available_display": qty_out(level.on_hand_qty, product.stock_unit),
                    "requested_qty": need,
                    "missing_qty": need - level.on_hand_qty,
                    "missing_display": qty_out(need - level.on_hand_qty, product.stock_unit),
                }
            )
    allowed = ctx.is_owner or "stock.adjust" in ctx.permissions or stall.allow_unrecorded_stock_add
    if shortfalls and not add_missing:
        raise InsufficientStock(
            "Not enough stock recorded for this sale.",
            details={"shortfalls": shortfalls, "can_add_missing_stock": allowed},
        )
    if shortfalls and not allowed:
        raise UnrecordedStockNotPermitted(details={"shortfalls": shortfalls})
    for short in shortfalls:
        product = next(p for p in products.values() if p.public_id == short["product"])
        posting = _posting(ctx, actor, stall, product.id, day)
        ledger.receive(
            posting,
            short["missing_qty"],
            origin=BatchOrigin.UNRECORDED,
            movement_type=MovementType.UNRECORDED_ARRIVAL,
            source_type="WALKIN_SALE",
            source_id=sale.id,
            posting_key=f"WS:{sale.id}:UNRECORDED:{product.id}",
            unit_cost=None,
            arrived_at=now,
            level=levels[product.id],
        )
        by_product[product.id][-1].unrecorded_stock_added = short["missing_qty"]
        audit(
            ctx,
            actor,
            "stock.unrecorded_added",
            "walkin_sale",
            sale,
            reason="Walk-in sale beyond recorded stock (owner review)",
            after={"product": product.public_id, "qty": short["missing_qty"]},
        )
    for pid in sorted(by_product):
        posting = _posting(ctx, actor, stall, pid, day)
        for item in by_product[pid]:
            ledger.issue(
                posting,
                item.quantity,
                movement_type=MovementType.SALE_WALKIN,
                source_type="WALKIN_ITEM",
                source_id=item.id,
                key_prefix=f"WSI:{item.id}",
                level=levels[pid],
            )


def _posting(ctx: TenantContext, actor: User, stall: Stall, product_id: int, day):
    return ledger.Posting(
        tenant_id=ctx.tenant_id,
        stall_id=stall.id,
        product_id=product_id,
        actor_id=actor.id,
        business_date=day,
    )


# ---------------------------------------------------------------- void


def void_sale(ctx: TenantContext, actor: User, public_id: str, reason: str) -> dict:
    stall = get_stall(ctx)

    def work() -> dict:
        sale = _get_sale(ctx, stall, public_id, lock=True)
        if sale.status == SaleStatus.VOIDED:
            raise SaleAlreadyVoided()
        if sale.business_date != today_ist():
            raise VoidWindowClosed(details={"business_date": sale.business_date.isoformat()})
        now = utcnow()
        items = list(
            db.session.execute(
                select(WalkinSaleItem)
                .where(WalkinSaleItem.walkin_sale_id == sale.id)
                .order_by(WalkinSaleItem.product_id, WalkinSaleItem.id)
            ).scalars()
        )
        for item in items:
            ledger.restore(
                _posting(ctx, actor, stall, item.product_id, today_ist()),
                source_type="WALKIN_ITEM",
                source_id=item.id,
            )
        sale.status = SaleStatus.VOIDED
        sale.voided_by = actor.id
        sale.voided_at = now
        sale.void_reason = reason
        for payment in db.session.execute(
            select(Payment).where(
                Payment.walkin_sale_id == sale.id, Payment.status == PaymentStatus.RECORDED
            )
        ).scalars():
            payment.status = PaymentStatus.VOIDED
            payment.voided_by = actor.id
            payment.voided_at = now
            payment.void_reason = reason
        db.session.flush()
        credit.reverse_sale(ctx, actor, sale)
        audit(
            ctx,
            actor,
            "sale.voided",
            "walkin_sale",
            sale,
            reason=reason,
            before={"status": SaleStatus.COMPLETED},
            after={
                "status": SaleStatus.VOIDED,
                "receipt_number": sale.receipt_number,
                "total": money_out(sale.total_amount),
            },
        )
        return sale_payload(sale)

    try:
        return atomic(work)
    except ledger.StockPostingError as exc:
        raise StockConflict() from exc


# ---------------------------------------------------------------- reads


def _get_sale(ctx: TenantContext, stall: Stall, public_id: str, *, lock: bool = False):
    query = select(WalkinSale).where(
        WalkinSale.tenant_id == ctx.tenant_id,
        WalkinSale.stall_id == stall.id,
        WalkinSale.public_id == public_id,
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    sale = db.session.execute(query).scalar_one_or_none()
    if sale is None:
        raise SaleNotFound()
    return sale


def _item_payload(item: WalkinSaleItem, product_ids: dict[int, str]) -> dict:
    unit = item.stock_unit
    return {
        "line_no": item.line_no,
        "product": {"id": product_ids.get(item.product_id), **item.product_name_snapshot},
        "preparation": item.preparation_code,
        "sale_unit": item.sale_unit,
        "billing_basis": item.billing_basis,
        "quantity": item.quantity,
        "quantity_display": qty_out(item.quantity, unit),
        "pieces": item.pieces,
        "net_weight_g": item.actual_net_g,
        "billed_qty": item.billed_qty,
        "list_unit_price": money_out(item.list_unit_price),
        "unit_price": money_out(item.unit_price),
        "price_overridden": item.unit_price != item.list_unit_price,
        "price_override_reason": item.price_override_reason,
        "prep_charge_type": item.prep_charge_type,
        "prep_charge_amount": money_out(item.prep_charge_amount),
        "item_amount": money_out(item.item_amount),
        "preparation_amount": money_out(item.prep_amount),
        "line_amount": money_out(item.line_amount),
        "note": item.note,
        "unrecorded_stock_added": item.unrecorded_stock_added or 0,
    }


def _payment_payload(p: Payment) -> dict:
    return {
        "id": p.public_id,
        "method": p.method,
        "amount": money_out(p.amount),
        "tendered": money_out(p.tendered_amount),
        "change": money_out(p.tendered_amount - p.amount) if p.tendered_amount else None,
        "upi_utr": p.upi_utr,
        "reference": p.reference,
        "status": p.status,
    }


def sale_payload(sale: WalkinSale) -> dict:
    items = list(
        db.session.execute(
            select(WalkinSaleItem)
            .where(WalkinSaleItem.walkin_sale_id == sale.id)
            .order_by(WalkinSaleItem.line_no)
        ).scalars()
    )
    product_ids = (
        dict(
            db.session.execute(
                select(Product.id, Product.public_id).where(
                    Product.id.in_({i.product_id for i in items})
                )
            ).all()
        )
        if items
        else {}
    )
    payments = list(
        db.session.execute(
            select(Payment).where(Payment.walkin_sale_id == sale.id).order_by(Payment.id)
        ).scalars()
    )
    customer = (
        db.session.get(StallCustomer, sale.stall_customer_id) if sale.stall_customer_id else None
    )
    users = users_brief([sale.created_by, sale.voided_by, sale.discount_by])
    return {
        **_summary(sale, customer, users),
        "items": [_item_payload(i, product_ids) for i in items],
        "payments": [_payment_payload(p) for p in payments],
        "discount_reason": sale.discount_reason,
        "discount_by": users.get(sale.discount_by),
        "note": sale.note,
        "void_reason": sale.void_reason,
        "voided_at": iso(sale.voided_at),
        "voided_by": users.get(sale.voided_by),
        "client_txn_id": sale.client_txn_id,
    }


def _summary(sale: WalkinSale, customer: StallCustomer | None, users: dict) -> dict:
    return {
        "id": sale.public_id,
        "receipt_number": sale.receipt_number,
        "status": sale.status,
        "is_void": sale.status == SaleStatus.VOIDED,
        "customer": customer_brief(customer),
        "items_amount": money_out(sale.items_amount),
        "preparation_amount": money_out(sale.prep_amount),
        "discount_amount": money_out(sale.discount_amount),
        "rounding_amount": money_out(sale.rounding_amount),
        "total_amount": money_out(sale.total_amount),
        "paid_amount": money_out(sale.paid_amount),
        "credit_amount": money_out(sale.credit_amount),
        "change_given": money_out(sale.change_given),
        "business_date": sale.business_date.isoformat(),
        "created_at": iso(sale.created_at),
        "created_by": users.get(sale.created_by),
    }


def sale_summary_rows(sales: list[WalkinSale], *, with_items: bool = False) -> list[dict]:
    if not sales:
        return []
    customers = {
        c.id: c
        for c in db.session.execute(
            select(StallCustomer).where(
                StallCustomer.id.in_({s.stall_customer_id for s in sales if s.stall_customer_id})
            )
        ).scalars()
    }
    users = users_brief(s.created_by for s in sales)
    methods: dict[int, list[str]] = defaultdict(list)
    for sale_id, method in db.session.execute(
        select(Payment.walkin_sale_id, Payment.method).where(
            Payment.walkin_sale_id.in_([s.id for s in sales])
        )
    ).all():
        methods[sale_id].append(method)
    items: dict[int, list[dict]] = defaultdict(list)
    if with_items:
        for item in db.session.execute(
            select(WalkinSaleItem)
            .where(WalkinSaleItem.walkin_sale_id.in_([s.id for s in sales]))
            .order_by(WalkinSaleItem.walkin_sale_id, WalkinSaleItem.line_no)
        ).scalars():
            items[item.walkin_sale_id].append(
                {
                    "product": item.product_name_snapshot,
                    "preparation": item.preparation_code,
                    "quantity_display": qty_out(item.quantity, item.stock_unit),
                    "unit_price": money_out(item.unit_price),
                    "line_amount": money_out(item.line_amount),
                }
            )
    out = []
    for sale in sales:
        row = {
            **_summary(sale, customers.get(sale.stall_customer_id), users),
            "payment_methods": sorted(
                set(methods[sale.id]) | ({PaymentMethod.CREDIT} if sale.credit_amount else set())
            ),
        }
        if with_items:
            row["items"] = items[sale.id]
        out.append(row)
    return out


def get_sale(ctx: TenantContext, public_id: str) -> dict:
    return sale_payload(_get_sale(ctx, get_stall(ctx), public_id))


def list_sales(ctx: TenantContext, query: dict) -> dict:
    stall = get_stall(ctx)
    date_to = query.get("date_to") or today_ist()
    date_from = query.get("date_from") or date_to
    stmt = select(WalkinSale).where(
        WalkinSale.tenant_id == ctx.tenant_id,
        WalkinSale.stall_id == stall.id,
        WalkinSale.business_date >= date_from,
        WalkinSale.business_date <= date_to,
    )
    if query.get("status"):
        stmt = stmt.where(WalkinSale.status == query["status"])
    if query.get("receipt_number"):
        stmt = stmt.where(WalkinSale.receipt_number == query["receipt_number"])
    if query.get("customer"):
        customer_id = db.session.execute(
            select(StallCustomer.id).where(
                StallCustomer.stall_id == stall.id, StallCustomer.public_id == query["customer"]
            )
        ).scalar_one_or_none()
        stmt = stmt.where(WalkinSale.stall_customer_id == (customer_id or 0))
    rows = list(
        db.session.execute(
            stmt.order_by(WalkinSale.id.desc()).limit(query["limit"] + 1).offset(query["offset"])
        ).scalars()
    )
    return {
        "date_from": date_from.isoformat(),
        "date_to": date_to.isoformat(),
        "sales": sale_summary_rows(rows[: query["limit"]]),
        "has_more": len(rows) > query["limit"],
    }


def daily_summary(ctx: TenantContext, day=None) -> dict:
    """M11-F9 / DATABASE_DESIGN §8.13: the day's walk-in sales by payment method and staff,
    credit sold and collected, discounts, and stock added at the counter for review."""
    stall = get_stall(ctx)
    day = day or today_ist()
    base = (WalkinSale.stall_id == stall.id, WalkinSale.business_date == day)
    completed = (*base, WalkinSale.status == SaleStatus.COMPLETED)
    totals = db.session.execute(
        select(
            func.count(),
            func.coalesce(func.sum(WalkinSale.items_amount), 0),
            func.coalesce(func.sum(WalkinSale.prep_amount), 0),
            func.coalesce(func.sum(WalkinSale.discount_amount), 0),
            func.coalesce(func.sum(WalkinSale.rounding_amount), 0),
            func.coalesce(func.sum(WalkinSale.total_amount), 0),
            func.coalesce(func.sum(WalkinSale.credit_amount), 0),
        ).where(*completed)
    ).one()
    voided = db.session.execute(
        select(func.count(), func.coalesce(func.sum(WalkinSale.total_amount), 0)).where(
            *base, WalkinSale.status == SaleStatus.VOIDED
        )
    ).one()
    by_method = dict.fromkeys(PaymentMethod.ALL, ZERO)
    for method, amount in db.session.execute(
        select(Payment.method, func.sum(Payment.amount))
        .join(WalkinSale, WalkinSale.id == Payment.walkin_sale_id)
        .where(*completed, Payment.status == PaymentStatus.RECORDED)
        .group_by(Payment.method)
    ).all():
        by_method[method] = amount
    collected = dict.fromkeys(PaymentMethod.ALL, ZERO)
    for method, amount in db.session.execute(
        select(Payment.method, func.sum(Payment.amount))
        .where(
            Payment.stall_id == stall.id,
            Payment.business_date == day,
            Payment.credit_account_id.is_not(None),
            Payment.status == PaymentStatus.RECORDED,
        )
        .group_by(Payment.method)
    ).all():
        collected[method] = amount
    staff_rows = db.session.execute(
        select(WalkinSale.created_by, func.count(), func.sum(WalkinSale.total_amount))
        .where(*completed)
        .group_by(WalkinSale.created_by)
    ).all()
    users = users_brief(r[0] for r in staff_rows)
    product_rows = db.session.execute(
        select(
            WalkinSaleItem.product_id,
            WalkinSaleItem.stock_unit,
            func.sum(WalkinSaleItem.quantity),
            func.sum(WalkinSaleItem.line_amount),
            func.sum(WalkinSaleItem.unrecorded_stock_added),
        )
        .join(WalkinSale, WalkinSale.id == WalkinSaleItem.walkin_sale_id)
        .where(*completed)
        .group_by(WalkinSaleItem.product_id, WalkinSaleItem.stock_unit)
        .order_by(func.sum(WalkinSaleItem.line_amount).desc())
    ).all()
    product_map = (
        {
            p.id: p
            for p in db.session.execute(
                select(Product).where(Product.id.in_([r[0] for r in product_rows]))
            ).scalars()
        }
        if product_rows
        else {}
    )
    names = {p["id"]: p for p in products_payload(list(product_map.values()))}

    def product_brief(pid):
        product = product_map[pid]
        payload = names[product.public_id]
        return {
            "id": product.public_id,
            "display_name": payload["display_name"],
            "grade_label": payload["grade_label"],
        }

    cash_in_hand = by_method[PaymentMethod.CASH] + collected[PaymentMethod.CASH]
    return {
        "date": day.isoformat(),
        "sales_count": totals[0],
        "items_amount": money_out(totals[1]),
        "preparation_amount": money_out(totals[2]),
        "discount_amount": money_out(totals[3]),
        "rounding_amount": money_out(totals[4]),
        "total_sales": money_out(totals[5]),
        "credit_sales": money_out(totals[6]),
        "voided": {"count": voided[0], "amount": money_out(voided[1])},
        "payments_by_method": {k: money_out(v) for k, v in by_method.items()},
        "credit_collected_by_method": {k: money_out(v) for k, v in collected.items()},
        "cash_in_hand": money_out(cash_in_hand),
        "by_staff": [
            {"user": users.get(uid), "sales_count": n, "total": money_out(total)}
            for uid, n, total in staff_rows
        ],
        "by_product": [
            {
                "product": product_brief(pid),
                "quantity": int(qty),
                "quantity_display": qty_out(int(qty), unit),
                "amount": money_out(amount),
            }
            for pid, unit, qty, amount, _ in product_rows
        ],
        "unrecorded_stock_added": [
            {
                "product": product_brief(pid),
                "quantity": int(added),
                "quantity_display": qty_out(int(added), unit),
            }
            for pid, unit, _, _, added in product_rows
            if added
        ],
    }


# ---------------------------------------------------------------- settings


def get_settings(ctx: TenantContext) -> dict:
    stall = get_stall(ctx)
    return {"allow_unrecorded_stock_add": stall.allow_unrecorded_stock_add}


def update_settings(ctx: TenantContext, actor: User, data: dict) -> dict:
    stall = get_stall(ctx, lock=True)
    before = stall.allow_unrecorded_stock_add
    stall.allow_unrecorded_stock_add = data["allow_unrecorded_stock_add"]
    if before != stall.allow_unrecorded_stock_add:
        audit(
            ctx,
            actor,
            "stall.sales_settings_updated",
            "stall",
            stall,
            before={"allow_unrecorded_stock_add": before},
            after={"allow_unrecorded_stock_add": stall.allow_unrecorded_stock_add},
        )
    db.session.commit()
    return {"allow_unrecorded_stock_add": stall.allow_unrecorded_stock_add}
