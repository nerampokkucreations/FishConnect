"""Stall customer list (SRS M13-F4 to F6).

Every query is scoped to the server-resolved tenant and its stall; another stall's
customer id is simply not found (BR-M13-2, AC-M13-1). The phone number is unique per
stall (BR-M13-7): adding it twice returns CUSTOMER_DUPLICATE with the existing record.
Every change is audited.
"""

from __future__ import annotations

from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError

from app.core.errors import BusinessRuleViolation
from app.core.time import utcnow
from app.extensions import db
from app.modules.auth.models import User
from app.modules.catalog.master import escape_like
from app.modules.customers.errors import CustomerDuplicate, CustomerInactive, CustomerNotFound
from app.modules.customers.models import (
    CreditAccount,
    CustomerSource,
    CustomerStatus,
    StallCustomer,
)
from app.modules.inventory.common import audit, money_out, users_brief
from app.modules.sales.models import SaleStatus, WalkinSale
from app.modules.stalls.models import Stall
from app.modules.stalls.services import get_stall
from app.modules.tenancy.access import TenantContext

PROFILE_FIELDS = (
    "name",
    "phone",
    "customer_type",
    "address_line",
    "landmark",
    "locality",
    "pincode",
    "notes",
    "tags",
)


def iso(value) -> str | None:
    return None if value is None else value.isoformat() + "Z"


def get_customer(ctx: TenantContext, public_id: str, *, lock: bool = False) -> StallCustomer:
    stall = get_stall(ctx)
    query = select(StallCustomer).where(
        StallCustomer.tenant_id == ctx.tenant_id,
        StallCustomer.stall_id == stall.id,
        StallCustomer.public_id == public_id,
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    customer = db.session.execute(query).scalar_one_or_none()
    if customer is None:
        raise CustomerNotFound()
    return customer


def customer_brief(customer: StallCustomer | None) -> dict | None:
    if customer is None:
        return None
    return {
        "id": customer.public_id,
        "name": customer.name,
        "phone": customer.phone_e164,
        "customer_type": customer.customer_type,
        "status": customer.status,
    }


def customer_payload(customer: StallCustomer, users: dict | None = None) -> dict:
    users = users if users is not None else users_brief([customer.status_changed_by])
    return {
        **customer_brief(customer),
        "address": {
            "address_line": customer.address_line,
            "landmark": customer.landmark,
            "locality": customer.locality,
            "pincode": customer.pincode,
        },
        "notes": customer.notes,
        "tags": customer.tags or [],
        "status_reason": customer.status_reason,
        "status_changed_at": iso(customer.status_changed_at),
        "status_changed_by": users.get(customer.status_changed_by),
        "source": customer.source,
        "created_at": iso(customer.created_at),
        "updated_at": iso(customer.updated_at),
    }


def _phone_owner(stall_id: int, phone: str | None, exclude_id: int | None = None):
    if not phone:
        return None
    query = select(StallCustomer).where(
        StallCustomer.stall_id == stall_id, StallCustomer.phone_e164 == phone
    )
    if exclude_id is not None:
        query = query.where(StallCustomer.id != exclude_id)
    return db.session.execute(query).scalar_one_or_none()


def _duplicate(existing: StallCustomer) -> CustomerDuplicate:
    return CustomerDuplicate(details={"existing_customer": customer_brief(existing)})


def _apply(customer: StallCustomer, data: dict) -> None:
    for field in PROFILE_FIELDS:
        if field in data:
            value = data[field]
            if field == "tags" and value is not None:
                value = list(dict.fromkeys(value)) or None  # unique, order kept
            setattr(customer, "phone_e164" if field == "phone" else field, value)


def _snapshot(customer: StallCustomer) -> dict:
    return {
        "name": customer.name,
        "phone": customer.phone_e164,
        "customer_type": customer.customer_type,
        "address_line": customer.address_line,
        "landmark": customer.landmark,
        "locality": customer.locality,
        "pincode": customer.pincode,
        "notes": customer.notes,
        "tags": customer.tags or [],
    }


def create_customer(
    ctx: TenantContext, actor: User, data: dict, *, source: str = CustomerSource.MANUAL
) -> dict:
    stall = get_stall(ctx)
    existing = _phone_owner(stall.id, data.get("phone"))
    if existing is not None:
        raise _duplicate(existing)
    customer = StallCustomer(
        tenant_id=ctx.tenant_id,
        stall_id=stall.id,
        source=source,
        created_by=actor.id,
        status=CustomerStatus.ACTIVE,
    )
    _apply(customer, data)
    db.session.add(customer)
    try:
        db.session.flush()
    except IntegrityError as exc:
        db.session.rollback()
        existing = _phone_owner(stall.id, data.get("phone"))
        if existing is not None:
            raise _duplicate(existing) from exc
        raise
    audit(ctx, actor, "customer.created", "stall_customer", customer, after=_snapshot(customer))
    db.session.commit()
    return customer_detail(ctx, customer)


def update_customer(ctx: TenantContext, actor: User, public_id: str, data: dict) -> dict:
    customer = get_customer(ctx, public_id, lock=True)
    if "phone" in data:
        existing = _phone_owner(customer.stall_id, data["phone"], exclude_id=customer.id)
        if existing is not None:
            db.session.rollback()
            raise _duplicate(existing)
    before = _snapshot(customer)
    _apply(customer, data)
    after = _snapshot(customer)
    changed = {k for k in after if after[k] != before[k]}
    if changed:
        try:
            db.session.flush()
        except IntegrityError as exc:
            db.session.rollback()
            existing = _phone_owner(customer.stall_id, data.get("phone"), customer.id)
            if existing is not None:
                raise _duplicate(existing) from exc
            raise
        action = "customer.notes_updated" if changed == {"notes"} else "customer.updated"
        audit(
            ctx,
            actor,
            action,
            "stall_customer",
            customer,
            before={k: before[k] for k in changed},
            after={k: after[k] for k in changed},
        )
    db.session.commit()
    return customer_detail(ctx, customer)


STATUS_ACTIONS = {
    "block": (CustomerStatus.BLOCKED, "customer.blocked"),
    "unblock": (CustomerStatus.ACTIVE, "customer.unblocked"),
    "deactivate": (CustomerStatus.INACTIVE, "customer.deactivated"),
    "activate": (CustomerStatus.ACTIVE, "customer.activated"),
}


def set_status(
    ctx: TenantContext, actor: User, public_id: str, action: str, reason: str | None
) -> dict:
    """Block / unblock (M13-F6) and archive / reactivate. Unblock only lifts a block and
    activate only reactivates an archived customer, so one can't undo the other."""
    new_status, audit_action = STATUS_ACTIONS[action]
    customer = get_customer(ctx, public_id, lock=True)
    allowed_from = {
        "block": (CustomerStatus.ACTIVE, CustomerStatus.INACTIVE),
        "unblock": (CustomerStatus.BLOCKED,),
        "deactivate": (CustomerStatus.ACTIVE,),
        "activate": (CustomerStatus.INACTIVE,),
    }[action]
    if customer.status == new_status:
        db.session.rollback()
        return customer_detail(ctx, customer)  # already there: nothing to do
    if customer.status not in allowed_from:
        db.session.rollback()
        raise BusinessRuleViolation(
            f"A {customer.status.lower()} customer can't be changed this way.",
            code="CUSTOMER_STATUS_INVALID",
            details={"status": customer.status, "action": action},
        )
    before = customer.status
    customer.status = new_status
    customer.status_reason = reason if new_status != CustomerStatus.ACTIVE else None
    customer.status_changed_by = actor.id
    customer.status_changed_at = utcnow()
    db.session.flush()
    audit(
        ctx,
        actor,
        audit_action,
        "stall_customer",
        customer,
        reason=reason,
        before={"status": before},
        after={"status": new_status},
    )
    db.session.commit()
    return customer_detail(ctx, customer)


# ---------------------------------------------------------------- reads


def _stats(customer_ids: list[int]) -> dict[int, dict]:
    if not customer_ids:
        return {}
    completed = WalkinSale.status == SaleStatus.COMPLETED
    rows = db.session.execute(
        select(
            WalkinSale.stall_customer_id,
            func.sum(case((completed, 1), else_=0)),
            func.sum(case((completed, WalkinSale.total_amount), else_=0)),
            func.max(case((completed, WalkinSale.created_at), else_=None)),
            func.sum(case((completed, WalkinSale.credit_amount), else_=0)),
        )
        .where(WalkinSale.stall_customer_id.in_(customer_ids))
        .group_by(WalkinSale.stall_customer_id)
    ).all()
    out = {}
    for cid, count, spend, last, on_credit in rows:
        out[cid] = {
            "sales_count": int(count or 0),
            "total_spend": money_out(spend or 0),
            "credit_sales_total": money_out(on_credit or 0),
            "last_visit_at": iso(last),
        }
    return out


EMPTY_STATS = {
    "sales_count": 0,
    "total_spend": "0.00",
    "credit_sales_total": "0.00",
    "last_visit_at": None,
}


def _credit_brief(customer_ids: list[int]) -> dict[int, CreditAccount]:
    if not customer_ids:
        return {}
    return {
        a.stall_customer_id: a
        for a in db.session.execute(
            select(CreditAccount).where(CreditAccount.stall_customer_id.in_(customer_ids))
        ).scalars()
    }


def customer_detail(ctx: TenantContext, customer: StallCustomer) -> dict:
    from app.modules.customers import credit  # credit builds on this module

    account = _credit_brief([customer.id]).get(customer.id)
    return {
        **customer_payload(customer),
        "stats": _stats([customer.id]).get(customer.id, EMPTY_STATS),
        "credit": credit.account_summary(account) if account else None,
    }


def get_customer_detail(ctx: TenantContext, public_id: str) -> dict:
    return customer_detail(ctx, get_customer(ctx, public_id))


def list_customers(ctx: TenantContext, query: dict) -> dict:
    stall = get_stall(ctx)
    stmt = select(StallCustomer).where(
        StallCustomer.tenant_id == ctx.tenant_id, StallCustomer.stall_id == stall.id
    )
    if query.get("q"):
        text = query["q"].strip()
        digits = "".join(ch for ch in text if ch.isdigit())
        conditions = [StallCustomer.name.like(f"%{escape_like(text)}%", escape="\\")]
        if len(digits) >= 3:
            conditions.append(StallCustomer.phone_e164.like(f"%{digits}%"))
        stmt = stmt.where(or_(*conditions))
    if query.get("status"):
        stmt = stmt.where(StallCustomer.status == query["status"])
    if query.get("customer_type"):
        stmt = stmt.where(StallCustomer.customer_type == query["customer_type"])
    if query.get("has_credit") is not None:
        has = (
            select(CreditAccount.id)
            .where(CreditAccount.stall_customer_id == StallCustomer.id)
            .exists()
        )
        stmt = stmt.where(has if query["has_credit"] else ~has)
    total = db.session.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = list(
        db.session.execute(
            stmt.order_by(StallCustomer.name, StallCustomer.id)
            .limit(query["limit"])
            .offset(query["offset"])
        ).scalars()
    )
    ids = [c.id for c in rows]
    stats = _stats(ids)
    accounts = _credit_brief(ids)
    users = users_brief(c.status_changed_by for c in rows)
    return {
        "customers": [
            {
                **customer_payload(c, users),
                "stats": stats.get(c.id, EMPTY_STATS),
                "credit_balance": money_out(accounts[c.id].balance) if c.id in accounts else None,
            }
            for c in rows
        ],
        "total": total,
        "limit": query["limit"],
        "offset": query["offset"],
    }


def purchase_history(ctx: TenantContext, public_id: str, query: dict) -> dict:
    """M13-F5: this stall's sales to this customer only (AC-M13-1), newest first."""
    from app.modules.sales.services import sale_summary_rows

    customer = get_customer(ctx, public_id)
    stmt = select(WalkinSale).where(
        WalkinSale.stall_id == customer.stall_id,
        WalkinSale.stall_customer_id == customer.id,
    )
    if not query.get("include_voided"):
        stmt = stmt.where(WalkinSale.status == SaleStatus.COMPLETED)
    if query.get("date_from"):
        stmt = stmt.where(WalkinSale.business_date >= query["date_from"])
    if query.get("date_to"):
        stmt = stmt.where(WalkinSale.business_date <= query["date_to"])
    sales = list(
        db.session.execute(
            stmt.order_by(WalkinSale.id.desc()).limit(query["limit"] + 1).offset(query["offset"])
        ).scalars()
    )
    page = sales[: query["limit"]]
    return {
        "customer": customer_brief(customer),
        "stats": _stats([customer.id]).get(customer.id, EMPTY_STATS),
        "sales": sale_summary_rows(page, with_items=True),
        "has_more": len(sales) > query["limit"],
    }


def resolve_for_sale(stall: Stall, public_id: str) -> StallCustomer:
    """The customer of a new sale: must exist at this stall and not be archived."""
    customer = db.session.execute(
        select(StallCustomer).where(
            StallCustomer.stall_id == stall.id, StallCustomer.public_id == public_id
        )
    ).scalar_one_or_none()
    if customer is None:
        raise CustomerNotFound(details={"customer": public_id})
    if customer.status == CustomerStatus.INACTIVE:
        raise CustomerInactive(details={"customer": public_id})
    return customer
