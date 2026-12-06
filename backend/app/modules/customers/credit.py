"""Customer credit book (SRS M14).

* Credit is optional and per customer: the owner (``credit.manage``) enables it with a
  limit, settlement cycle and grace days, and can change, suspend or close it (closing
  needs a zero balance). The customer needs a phone number (CREDIT_CUSTOMER_PHONE_REQUIRED).
* The balance is never edited: every change is an immutable ``credit_transactions`` row
  (SALE, REPAYMENT, WRITE_OFF, REVERSAL) and the cached balance is updated in the same
  transaction under a row lock on the account, so concurrent credit sales queue up and
  can't both slip under the limit.
* A credit sale must fit the limit (BR-M14-2) unless the owner overrides it with a reason,
  and is refused while the customer is overdue (BR-M14-3) or blocked.
* Repayments may exceed the balance by CREDIT_ADVANCE_MAX (an advance, with a warning).
* Aging and the due date use FIFO allocation (BR-M14-4); see ``credit_math``.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from flask import current_app
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.errors import ValidationFailed
from app.core.time import utcnow
from app.extensions import db
from app.modules.auth.models import User
from app.modules.customers import credit_math
from app.modules.customers.errors import (
    CreditAlreadyEnabled,
    CreditBalanceNotZero,
    CreditCustomerPhoneRequired,
    CreditLimitExceeded,
    CreditNotEnabled,
    CreditOverdueBlocked,
    CreditOverrideNotPermitted,
    CreditSuspended,
    CustomerBlocked,
    CustomerInactive,
    RepaymentTooLarge,
    WriteOffTooLarge,
)
from app.modules.customers.models import (
    CreditAccount,
    CreditStatus,
    CreditTransaction,
    CreditTxnType,
    CustomerStatus,
    SettlementCycle,
    StallCustomer,
)
from app.modules.customers.services import customer_brief, get_customer, iso
from app.modules.inventory.common import audit, money_out, today_ist, users_brief
from app.modules.inventory.errors import IdempotencyKeyReused
from app.modules.inventory.tx import atomic
from app.modules.sales.models import Payment, PaymentStatus, WalkinSale
from app.modules.stalls.serializers import names_payload
from app.modules.stalls.services import get_stall
from app.modules.tenancy.access import TenantContext

ZERO = Decimal("0.00")


def _limit_details(account: CreditAccount, requested: Decimal) -> dict:
    return {
        "credit_limit": money_out(account.credit_limit),
        "balance": money_out(account.balance),
        "available": money_out(max(account.credit_limit - account.balance, ZERO)),
        "requested": money_out(requested),
    }


def can_manage_credit(ctx: TenantContext) -> bool:
    return ctx.is_owner or "credit.manage" in ctx.permissions


def get_account(customer: StallCustomer, *, lock: bool = False) -> CreditAccount:
    query = select(CreditAccount).where(
        CreditAccount.stall_id == customer.stall_id,
        CreditAccount.stall_customer_id == customer.id,
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    account = db.session.execute(query).scalar_one_or_none()
    if account is None:
        raise CreditNotEnabled()
    return account


# ---------------------------------------------------------------- ledger posting


def _post(
    account: CreditAccount,
    *,
    txn_type: str,
    amount: Decimal,
    actor: User,
    posting_key: str,
    business_date: date,
    walkin_sale_id: int | None = None,
    payment_id: int | None = None,
    reversal_of_id: int | None = None,
    note: str | None = None,
    limit_override_reason: str | None = None,
) -> CreditTransaction:
    """Append one ledger row and move the cached balance. The account must be locked."""
    account.balance = account.balance + amount
    account.version += 1
    txn = CreditTransaction(
        tenant_id=account.tenant_id,
        stall_id=account.stall_id,
        credit_account_id=account.id,
        txn_type=txn_type,
        amount=amount,
        balance_after=account.balance,
        walkin_sale_id=walkin_sale_id,
        payment_id=payment_id,
        reversal_of_id=reversal_of_id,
        note=note,
        limit_override_reason=limit_override_reason,
        posting_key=posting_key,
        business_date=business_date,
        created_by=actor.id,
    )
    db.session.add(txn)
    db.session.flush()
    return txn


def _outstanding(account: CreditAccount) -> list[credit_math.Outstanding]:
    rows = db.session.execute(
        select(
            CreditTransaction.id,
            CreditTransaction.txn_type,
            CreditTransaction.amount,
            CreditTransaction.business_date,
            CreditTransaction.reversal_of_id,
        ).where(CreditTransaction.credit_account_id == account.id)
    ).all()
    reversed_ids = {r.reversal_of_id for r in rows if r.txn_type == CreditTxnType.REVERSAL}
    charges = [
        credit_math.Charge(r.business_date, r.amount)
        for r in rows
        if r.txn_type == CreditTxnType.SALE and r.id not in reversed_ids
    ]
    credits = -sum(
        (
            r.amount
            for r in rows
            if r.txn_type in (CreditTxnType.REPAYMENT, CreditTxnType.WRITE_OFF)
        ),
        ZERO,
    )
    return credit_math.allocate(charges, credits)


def account_summary(account: CreditAccount, today: date | None = None) -> dict:
    today = today or today_ist()
    outstanding = _outstanding(account)
    oldest = min((o.day for o in outstanding), default=None)
    cycle_days = SettlementCycle.DAYS[account.settlement_cycle]
    due = credit_math.due_date(oldest, cycle_days, account.grace_days)
    overdue = credit_math.is_overdue(oldest, cycle_days, account.grace_days, today)
    return {
        "id": account.public_id,
        "status": account.status,
        "credit_limit": money_out(account.credit_limit),
        "balance": money_out(account.balance),
        "available": money_out(max(account.credit_limit - account.balance, ZERO)),
        "advance": money_out(max(-account.balance, ZERO)),
        "settlement_cycle": account.settlement_cycle,
        "grace_days": account.grace_days,
        "oldest_unpaid_date": oldest.isoformat() if oldest else None,
        "due_date": due.isoformat() if due else None,
        "is_overdue": overdue,
        "aging": {k: money_out(v) for k, v in credit_math.aging(outstanding, today).items()},
        "created_at": iso(account.created_at),
    }


# ---------------------------------------------------------------- set up / change


def enable_credit(ctx: TenantContext, actor: User, public_id: str, data: dict) -> dict:
    customer = get_customer(ctx, public_id, lock=True)
    try:
        if not customer.phone_e164:
            raise CreditCustomerPhoneRequired()
        if customer.status == CustomerStatus.BLOCKED:
            raise CustomerBlocked()
        if customer.status == CustomerStatus.INACTIVE:
            raise CustomerInactive()
        existing = db.session.execute(
            select(CreditAccount.id).where(CreditAccount.stall_customer_id == customer.id)
        ).first()
        if existing is not None:
            raise CreditAlreadyEnabled()
        grace = data.get("grace_days")
        account = CreditAccount(
            tenant_id=ctx.tenant_id,
            stall_id=customer.stall_id,
            stall_customer_id=customer.id,
            credit_limit=data["credit_limit"],
            settlement_cycle=data["settlement_cycle"],
            grace_days=current_app.config["CREDIT_DEFAULT_GRACE_DAYS"] if grace is None else grace,
            status=CreditStatus.ACTIVE,
            balance=ZERO,
            created_by=actor.id,
        )
        db.session.add(account)
        db.session.flush()
        audit(
            ctx,
            actor,
            "credit.enabled",
            "credit_account",
            account,
            after={
                "customer": customer.public_id,
                "credit_limit": money_out(account.credit_limit),
                "settlement_cycle": account.settlement_cycle,
                "grace_days": account.grace_days,
            },
        )
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        raise CreditAlreadyEnabled() from exc
    except Exception:
        db.session.rollback()
        raise
    return {"customer": customer_brief(customer), "credit": account_summary(account)}


def update_credit(ctx: TenantContext, actor: User, public_id: str, data: dict) -> dict:
    customer = get_customer(ctx, public_id)
    try:
        account = get_account(customer, lock=True)
        fields = ("credit_limit", "settlement_cycle", "grace_days", "status")
        before = {f: getattr(account, f) for f in fields}
        if data.get("status") == CreditStatus.CLOSED and account.balance != 0:
            raise CreditBalanceNotZero(details={"balance": money_out(account.balance)})
        if data.get("status") == CreditStatus.ACTIVE and customer.status != CustomerStatus.ACTIVE:
            raise (
                CustomerBlocked()
                if customer.status == CustomerStatus.BLOCKED
                else (CustomerInactive())
            )
        for f in fields:
            if f in data:
                setattr(account, f, data[f])
        after = {f: getattr(account, f) for f in fields}
        changed = [f for f in fields if before[f] != after[f]]
        if changed:
            account.version += 1
            db.session.flush()

            def out(values):
                return {
                    f: money_out(values[f]) if f == "credit_limit" else values[f] for f in changed
                }

            audit(
                ctx,
                actor,
                "credit.updated",
                "credit_account",
                account,
                reason=data.get("reason"),
                before=out(before),
                after=out(after),
            )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return {"customer": customer_brief(customer), "credit": account_summary(account)}


# ---------------------------------------------------------------- credit sales (walk-in)


def charge_sale(
    ctx: TenantContext,
    actor: User,
    customer: StallCustomer,
    sale: WalkinSale,
    amount: Decimal,
    *,
    override_reason: str | None,
) -> CreditTransaction:
    """Put ``amount`` of a walk-in sale on the customer's account (M11-F7, M14-F2).
    Runs inside the sale's transaction; the account row is locked."""
    if customer.status == CustomerStatus.BLOCKED:
        raise CustomerBlocked(details={"customer": customer.public_id})
    account = get_account(customer, lock=True)
    if account.status != CreditStatus.ACTIVE:
        raise CreditSuspended(details={"status": account.status})
    summary_today = today_ist()
    outstanding = _outstanding(account)
    oldest = min((o.day for o in outstanding), default=None)
    cycle_days = SettlementCycle.DAYS[account.settlement_cycle]
    if credit_math.is_overdue(oldest, cycle_days, account.grace_days, summary_today):
        raise CreditOverdueBlocked(
            details={
                "balance": money_out(account.balance),
                "oldest_unpaid_date": oldest.isoformat(),
                "due_date": credit_math.due_date(
                    oldest, cycle_days, account.grace_days
                ).isoformat(),
            }
        )
    over_limit = account.balance + amount > account.credit_limit
    if over_limit:
        if not override_reason:
            raise CreditLimitExceeded(details=_limit_details(account, amount))
        if not can_manage_credit(ctx):
            raise CreditOverrideNotPermitted(details=_limit_details(account, amount))
    txn = _post(
        account,
        txn_type=CreditTxnType.SALE,
        amount=amount,
        actor=actor,
        posting_key=f"SALE:{sale.id}",
        business_date=sale.business_date,
        walkin_sale_id=sale.id,
        limit_override_reason=override_reason if over_limit else None,
    )
    if over_limit:
        audit(
            ctx,
            actor,
            "credit.limit_overridden",
            "credit_account",
            account,
            reason=override_reason,
            after={"sale": sale.public_id, **_limit_details(account, amount)},
        )
    return txn


def reverse_sale(ctx: TenantContext, actor: User, sale: WalkinSale) -> CreditTransaction | None:
    """Voided credit sale: its ledger entry is reversed (BR-M14-5, AC-M14-3)."""
    original = db.session.execute(
        select(CreditTransaction).where(
            CreditTransaction.stall_id == sale.stall_id,
            CreditTransaction.walkin_sale_id == sale.id,
            CreditTransaction.txn_type == CreditTxnType.SALE,
        )
    ).scalar_one_or_none()
    if original is None:
        return None
    account = db.session.execute(
        select(CreditAccount)
        .where(CreditAccount.id == original.credit_account_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    return _post(
        account,
        txn_type=CreditTxnType.REVERSAL,
        amount=-original.amount,
        actor=actor,
        posting_key=f"SALE:{sale.id}:REV",
        business_date=today_ist(),
        walkin_sale_id=sale.id,
        reversal_of_id=original.id,
        note=sale.void_reason,
    )


# ---------------------------------------------------------------- repayments, write-offs


def _payment_payload(payment: Payment | None) -> dict | None:
    if payment is None:
        return None
    return {
        "id": payment.public_id,
        "method": payment.method,
        "amount": money_out(payment.amount),
        "upi_utr": payment.upi_utr,
        "reference": payment.reference,
        "status": payment.status,
        "received_at": iso(payment.received_at),
        "business_date": payment.business_date.isoformat(),
    }


def record_repayment(
    ctx: TenantContext, actor: User, public_id: str, data: dict
) -> tuple[dict, bool]:
    """M14-F5: a repayment is a payment plus a REPAYMENT ledger row, saved together.
    A repeated client_txn_id returns the first result."""
    customer = get_customer(ctx, public_id)
    stall_id = customer.stall_id
    today = today_ist()
    day = data.get("payment_date") or today
    back = current_app.config["CREDIT_REPAYMENT_BACKDATE_DAYS"]
    if day > today or day < today - timedelta(days=back):
        raise ValidationFailed(
            details={"fields": {"payment_date": [f"Use a date from the last {back} days."]}}
        )

    def existing():
        return db.session.execute(
            select(Payment).where(
                Payment.stall_id == stall_id, Payment.client_txn_id == data["client_txn_id"]
            )
        ).scalar_one_or_none()

    def replay(found: Payment):
        account = get_account(customer)
        if found.credit_account_id != account.id or (found.amount, found.method) != (
            data["amount"],
            data["method"],
        ):
            raise IdempotencyKeyReused()
        return _repayment_result(customer, account, found, []), False

    found = existing()
    if found is not None:
        return replay(found)
    advance_max = Decimal(current_app.config["CREDIT_ADVANCE_MAX"])

    def work():
        account = get_account(customer, lock=True)
        if account.status == CreditStatus.CLOSED:
            raise CreditSuspended(details={"status": account.status})
        amount = data["amount"]
        if amount > account.balance + advance_max:
            raise RepaymentTooLarge(
                details={
                    "balance": money_out(account.balance),
                    "maximum": money_out(max(account.balance, ZERO) + advance_max),
                }
            )
        now = utcnow()
        payment = Payment(
            tenant_id=ctx.tenant_id,
            stall_id=stall_id,
            credit_account_id=account.id,
            method=data["method"],
            amount=amount,
            upi_utr=data.get("upi_utr"),
            reference=data.get("reference"),
            status=PaymentStatus.RECORDED,
            received_by=actor.id,
            received_at=now,
            business_date=day,
            client_txn_id=data["client_txn_id"],
        )
        db.session.add(payment)
        db.session.flush()
        _post(
            account,
            txn_type=CreditTxnType.REPAYMENT,
            amount=-amount,
            actor=actor,
            posting_key=f"PAY:{payment.id}",
            business_date=day,
            payment_id=payment.id,
            note=data.get("note"),
        )
        warnings = ["ADVANCE_RECORDED"] if account.balance < 0 else []
        audit(
            ctx,
            actor,
            "credit.repayment_recorded",
            "credit_account",
            account,
            after={
                "payment": payment.public_id,
                "amount": money_out(amount),
                "method": payment.method,
                "balance": money_out(account.balance),
            },
        )
        return _repayment_result(customer, account, payment, warnings)

    try:
        return atomic(work), True
    except IntegrityError:
        found = existing()
        if found is not None:
            return replay(found)
        raise


def _repayment_result(customer, account, payment, warnings) -> dict:
    return {
        "customer": customer_brief(customer),
        "payment": _payment_payload(payment),
        "credit": account_summary(account),
        "warnings": warnings,
    }


def write_off(ctx: TenantContext, actor: User, public_id: str, data: dict) -> tuple[dict, bool]:
    """M14-F8: owner writes off bad debt, at most the outstanding balance."""
    customer = get_customer(ctx, public_id)
    key = f"WOFF:{data['client_txn_id']}"

    def existing():
        return db.session.execute(
            select(CreditTransaction).where(
                CreditTransaction.stall_id == customer.stall_id,
                CreditTransaction.posting_key == key,
            )
        ).scalar_one_or_none()

    found = existing()
    if found is not None:
        if found.amount != -data["amount"]:
            raise IdempotencyKeyReused()
        return {
            "customer": customer_brief(customer),
            "credit": account_summary(get_account(customer)),
        }, False

    def work():
        account = get_account(customer, lock=True)
        if data["amount"] > account.balance:
            raise WriteOffTooLarge(details={"balance": money_out(account.balance)})
        _post(
            account,
            txn_type=CreditTxnType.WRITE_OFF,
            amount=-data["amount"],
            actor=actor,
            posting_key=key,
            business_date=today_ist(),
            note=data["reason"],
        )
        audit(
            ctx,
            actor,
            "credit.written_off",
            "credit_account",
            account,
            reason=data["reason"],
            after={"amount": money_out(data["amount"]), "balance": money_out(account.balance)},
        )
        return {"customer": customer_brief(customer), "credit": account_summary(account)}

    try:
        return atomic(work), True
    except IntegrityError:
        if existing() is not None:
            return {
                "customer": customer_brief(customer),
                "credit": account_summary(get_account(customer)),
            }, False
        raise


# ---------------------------------------------------------------- ledger, statements


def _txn_rows(rows: list[CreditTransaction]) -> list[dict]:
    sales = (
        {
            s.id: s
            for s in db.session.execute(
                select(WalkinSale).where(
                    WalkinSale.id.in_({r.walkin_sale_id for r in rows if r.walkin_sale_id})
                )
            ).scalars()
        }
        if any(r.walkin_sale_id for r in rows)
        else {}
    )
    payments = (
        {
            p.id: p
            for p in db.session.execute(
                select(Payment).where(Payment.id.in_({r.payment_id for r in rows if r.payment_id}))
            ).scalars()
        }
        if any(r.payment_id for r in rows)
        else {}
    )
    users = users_brief(r.created_by for r in rows)
    out = []
    for r in rows:
        sale = sales.get(r.walkin_sale_id)
        out.append(
            {
                "id": r.public_id,
                "type": r.txn_type,
                "amount": money_out(r.amount),
                "debit": money_out(r.amount) if r.amount > 0 else None,
                "credit": money_out(-r.amount) if r.amount < 0 else None,
                "balance_after": money_out(r.balance_after),
                "business_date": r.business_date.isoformat(),
                "sale": {"id": sale.public_id, "receipt_number": sale.receipt_number}
                if sale
                else None,
                "payment": _payment_payload(payments.get(r.payment_id)),
                "note": r.note,
                "limit_override_reason": r.limit_override_reason,
                "created_at": iso(r.created_at),
                "created_by": users.get(r.created_by),
            }
        )
    return out


def ledger(ctx: TenantContext, public_id: str, query: dict) -> dict:
    """M14-F4: the transaction history with running balance, newest first."""
    customer = get_customer(ctx, public_id)
    account = get_account(customer)
    stmt = select(CreditTransaction).where(CreditTransaction.credit_account_id == account.id)
    if query.get("date_from"):
        stmt = stmt.where(CreditTransaction.business_date >= query["date_from"])
    if query.get("date_to"):
        stmt = stmt.where(CreditTransaction.business_date <= query["date_to"])
    rows = list(
        db.session.execute(
            stmt.order_by(CreditTransaction.id.desc())
            .limit(query["limit"] + 1)
            .offset(query["offset"])
        ).scalars()
    )
    return {
        "customer": customer_brief(customer),
        "credit": account_summary(account),
        "transactions": _txn_rows(rows[: query["limit"]]),
        "has_more": len(rows) > query["limit"],
    }


def statement(ctx: TenantContext, public_id: str, query: dict) -> dict:
    """M14-F7: opening balance, the period's entries (oldest first) with running balance,
    totals, closing balance and today's aging - ready to share or print."""
    customer = get_customer(ctx, public_id)
    account = get_account(customer)
    stall = get_stall(ctx)
    date_to = query.get("date_to") or today_ist()
    date_from = query.get("date_from") or date_to - timedelta(days=30)
    opening = db.session.execute(
        select(func.coalesce(func.sum(CreditTransaction.amount), 0)).where(
            CreditTransaction.credit_account_id == account.id,
            CreditTransaction.business_date < date_from,
        )
    ).scalar_one()
    rows = list(
        db.session.execute(
            select(CreditTransaction)
            .where(
                CreditTransaction.credit_account_id == account.id,
                CreditTransaction.business_date >= date_from,
                CreditTransaction.business_date <= date_to,
            )
            .order_by(CreditTransaction.business_date, CreditTransaction.id)
        ).scalars()
    )
    running = Decimal(opening)
    entries = _txn_rows(rows)
    totals = dict.fromkeys(CreditTxnType.ALL, ZERO)
    for entry, row in zip(entries, rows, strict=True):
        running += row.amount
        entry["running_balance"] = money_out(running)
        totals[row.txn_type] += row.amount
    return {
        "stall": {
            **names_payload(stall),
            "code": stall.code,
            "phone": stall.contact_phone,
            "address": ", ".join(
                p for p in (stall.address_line1, stall.locality, stall.pincode) if p
            ),
        },
        "customer": customer_brief(customer),
        "period": {"from": date_from.isoformat(), "to": date_to.isoformat()},
        "opening_balance": money_out(Decimal(opening)),
        "entries": entries,
        "totals": {
            "sales": money_out(totals[CreditTxnType.SALE]),
            "repayments": money_out(-totals[CreditTxnType.REPAYMENT]),
            "write_offs": money_out(-totals[CreditTxnType.WRITE_OFF]),
            "reversals": money_out(totals[CreditTxnType.REVERSAL]),
        },
        "closing_balance": money_out(running),
        "credit": account_summary(account),
        "generated_at": iso(utcnow()),
    }


def receivables(ctx: TenantContext, query: dict) -> dict:
    """All credit customers with balances and aging, plus totals (M14-F6)."""
    stall = get_stall(ctx)
    stmt = (
        select(CreditAccount, StallCustomer)
        .join(StallCustomer, StallCustomer.id == CreditAccount.stall_customer_id)
        .where(CreditAccount.tenant_id == ctx.tenant_id, CreditAccount.stall_id == stall.id)
    )
    if query.get("status"):
        stmt = stmt.where(CreditAccount.status == query["status"])
    rows = db.session.execute(stmt.order_by(CreditAccount.balance.desc(), CreditAccount.id)).all()
    today = today_ist()
    items = []
    totals = {"balance": ZERO, "overdue_balance": ZERO, "advances": ZERO}
    aging_total = {name: ZERO for name, _, _ in credit_math.BUCKETS}
    for account, customer in rows:
        summary = account_summary(account, today)
        if query.get("overdue") is not None and summary["is_overdue"] != query["overdue"]:
            continue
        items.append({"customer": customer_brief(customer), "credit": summary})
        if account.balance > 0:
            totals["balance"] += account.balance
            if summary["is_overdue"]:
                totals["overdue_balance"] += account.balance
        else:
            totals["advances"] += -account.balance
        for k, v in summary["aging"].items():
            aging_total[k] += Decimal(v)
    page = items[query["offset"] : query["offset"] + query["limit"]]
    return {
        "date": today.isoformat(),
        "accounts": page,
        "count": len(items),
        "totals": {k: money_out(v) for k, v in totals.items()},
        "aging": {k: money_out(v) for k, v in aging_total.items()},
    }
