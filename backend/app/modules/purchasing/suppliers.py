"""Supplier master (SRS M07-F1). Suppliers are tenant-private (BR-M07-5): every query is
scoped to the server-resolved tenant."""

from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.modules.auth.models import User
from app.modules.catalog.master import escape_like
from app.modules.platform.audit import write_audit
from app.modules.purchasing.errors import SupplierDuplicate, SupplierNotFound
from app.modules.purchasing.models import Purchase, PurchaseStatus, Supplier
from app.modules.stalls.serializers import iso
from app.modules.tenancy.access import TenantContext

FIELDS = ("name", "supplier_type", "phone", "location_text", "notes")


def supplier_payload(supplier: Supplier) -> dict:
    return {
        "id": supplier.public_id,
        "name": supplier.name,
        "supplier_type": supplier.supplier_type,
        "phone": supplier.phone_e164,
        "location_text": supplier.location_text,
        "notes": supplier.notes,
        "is_active": supplier.is_active,
        "created_at": iso(supplier.created_at),
        "updated_at": iso(supplier.updated_at),
    }


def _audit(ctx: TenantContext, actor: User, action: str, supplier: Supplier, **kwargs) -> None:
    write_audit(
        action,
        entity_type="supplier",
        entity_id=supplier.id,
        entity_public_id=supplier.public_id,
        actor_user_id=actor.id,
        actor_role="OWNER" if ctx.is_owner else "EMPLOYEE",
        tenant_id=ctx.tenant_id,
        **kwargs,
    )


def get_supplier(ctx: TenantContext, public_id: str, *, lock: bool = False) -> Supplier:
    query = select(Supplier).where(
        Supplier.public_id == public_id, Supplier.tenant_id == ctx.tenant_id
    )
    if lock:
        query = query.with_for_update()
    supplier = db.session.execute(query).scalar_one_or_none()
    if supplier is None:
        raise SupplierNotFound()
    return supplier


def _check_phone(ctx: TenantContext, phone: str | None, exclude_id: int | None = None) -> None:
    if not phone:
        return
    query = select(Supplier.public_id).where(
        Supplier.tenant_id == ctx.tenant_id, Supplier.phone_e164 == phone
    )
    if exclude_id is not None:
        query = query.where(Supplier.id != exclude_id)
    existing = db.session.execute(query).scalar_one_or_none()
    if existing:
        raise SupplierDuplicate(details={"existing_supplier_id": existing})


def _apply(supplier: Supplier, data: dict) -> None:
    for field in FIELDS:
        if field in data:
            setattr(supplier, "phone_e164" if field == "phone" else field, data[field])


def _flush_or_duplicate(ctx: TenantContext, phone: str | None) -> None:
    try:
        db.session.flush()
    except IntegrityError as exc:  # concurrent insert with the same phone
        db.session.rollback()
        _check_phone(ctx, phone)
        raise exc


def create_supplier(ctx: TenantContext, actor: User, data: dict) -> dict:
    _check_phone(ctx, data["phone"])
    supplier = Supplier(tenant_id=ctx.tenant_id)
    _apply(supplier, data)
    db.session.add(supplier)
    _flush_or_duplicate(ctx, data["phone"])
    payload = supplier_payload(supplier)
    _audit(ctx, actor, "supplier.created", supplier, after={k: data[k] for k in FIELDS})
    db.session.commit()
    return payload


def update_supplier(ctx: TenantContext, actor: User, public_id: str, data: dict) -> dict:
    supplier = get_supplier(ctx, public_id, lock=True)
    if "phone" in data:
        _check_phone(ctx, data["phone"], exclude_id=supplier.id)
    before = supplier_payload(supplier)
    _apply(supplier, data)
    _flush_or_duplicate(ctx, data.get("phone"))
    after = supplier_payload(supplier)
    changed = {k: after[k] for k in after if after[k] != before[k] and k != "updated_at"}
    if changed:
        _audit(
            ctx,
            actor,
            "supplier.updated",
            supplier,
            before={k: before[k] for k in changed},
            after=changed,
        )
    db.session.commit()
    return after


def set_supplier_active(ctx: TenantContext, actor: User, public_id: str, active: bool) -> dict:
    supplier = get_supplier(ctx, public_id, lock=True)
    if supplier.is_active != active:
        supplier.is_active = active
        _audit(ctx, actor, "supplier." + ("activated" if active else "deactivated"), supplier)
        db.session.commit()
    return supplier_payload(supplier)


def list_suppliers(ctx: TenantContext, query: dict) -> dict:
    stmt = select(Supplier).where(Supplier.tenant_id == ctx.tenant_id)
    if query["status"] != "all":
        stmt = stmt.where(Supplier.is_active.is_(query["status"] == "active"))
    if query.get("supplier_type"):
        stmt = stmt.where(Supplier.supplier_type == query["supplier_type"])
    if query.get("q"):
        pattern = f"%{escape_like(query['q'].strip())}%"
        digits = "".join(ch for ch in query["q"] if ch.isdigit())
        conditions = [Supplier.name.like(pattern), Supplier.location_text.like(pattern)]
        if len(digits) >= 4:
            conditions.append(Supplier.phone_e164.like(f"%{digits}%"))
        stmt = stmt.where(or_(*conditions))
    stmt = stmt.order_by(Supplier.name, Supplier.id)
    rows = list(
        db.session.execute(stmt.limit(query["limit"] + 1).offset(query["offset"])).scalars()
    )
    return {
        "suppliers": [supplier_payload(s) for s in rows[: query["limit"]]],
        "has_more": len(rows) > query["limit"],
    }


def supplier_summary(supplier: Supplier) -> dict:
    """Totals over completed purchases (void and draft purchases are excluded)."""
    count, total, first, last = db.session.execute(
        select(
            func.count(Purchase.id),
            func.coalesce(func.sum(Purchase.total_amount), 0),
            func.min(Purchase.business_date),
            func.max(Purchase.business_date),
        ).where(
            Purchase.supplier_id == supplier.id,
            Purchase.tenant_id == supplier.tenant_id,
            Purchase.status == PurchaseStatus.COMPLETED,
        )
    ).one()
    return {
        "completed_purchases": count,
        "total_amount": f"{total:.2f}",
        "first_purchase_date": first.isoformat() if first else None,
        "last_purchase_date": last.isoformat() if last else None,
    }
