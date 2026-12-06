"""Stall products (SRS M04-F4..F8, M05-F3).

Isolation: every function takes the server-resolved TenantContext; the stall is loaded with
``Stall.tenant_id == ctx.tenant_id`` and products with ``Product.tenant_id == ctx.tenant_id``
*and* ``Product.stall_id == stall.id``. A product ID from another stall is simply not found.
Child rows (translations, photos) are written with the context's tenant and stall and are
guarded again by composite foreign keys in MySQL.
"""

from __future__ import annotations

from decimal import Decimal

from flask import current_app
from sqlalchemy import exists, func, or_, select
from sqlalchemy.exc import IntegrityError

from app.core.errors import ValidationFailed
from app.extensions import db
from app.modules.auth.models import User
from app.modules.catalog.errors import (
    CategoryInactive,
    NetRequiresPreparation,
    ProductDuplicate,
    ProductLockedField,
    ProductNotFound,
    ProductPhotoLimitReached,
    SpeciesInactive,
    SpeciesNotFound,
    StepMismatch,
)
from app.modules.catalog.master import escape_like
from app.modules.catalog.models import (
    BillingBasis,
    Category,
    FishSpecies,
    Product,
    ProductPhoto,
    ProductTranslation,
    SaleUnit,
    SpeciesSearchTerm,
    StockUnit,
    stock_unit_for,
)
from app.modules.catalog.schemas import PRESET_GRADES
from app.modules.catalog.serializers import product_payload, products_payload
from app.modules.catalog.text import normalize_term
from app.modules.images.models import Media
from app.modules.images.services import store_tenant_image
from app.modules.images.storage import get_storage
from app.modules.platform.audit import write_audit
from app.modules.pricing.models import ProductPreparation
from app.modules.stalls.models import Stall
from app.modules.stalls.services import get_stall
from app.modules.tenancy.access import TenantContext

LOCKED_FIELDS = ("sale_unit", "billing_basis")  # BR-M04-3
QTY_FIELDS = ("min_qty", "qty_step", "max_qty_per_order", "low_stock_threshold_qty")
MAX_ORDER_KG = Decimal(500)
MAX_ORDER_PIECES = 1000
DEFAULT_QTY = {  # SRS M04 required fields: KG 0.250 / 0.250; pieces 1 / 1
    StockUnit.GRAMS: (Decimal("0.250"), Decimal("0.250")),
    StockUnit.PIECES: (Decimal(1), Decimal(1)),
}
PIECE_WEIGHT_KG = (Decimal("0.010"), Decimal("20.000"))  # BR-M04-6
PACK_WEIGHT_KG = (Decimal("0.010"), Decimal("50.000"))


def _audit(ctx: TenantContext, actor: User, action: str, product: Product, **kwargs) -> None:
    write_audit(
        action,
        entity_type="product",
        entity_id=product.id,
        entity_public_id=product.public_id,
        actor_user_id=actor.id,
        actor_role="OWNER" if ctx.is_owner else "EMPLOYEE",
        tenant_id=ctx.tenant_id,
        **kwargs,
    )


def _field_error(field: str, message: str, error=ValidationFailed):
    return error(details={"fields": {field: [message]}})


def normalize_grade(grade: str | None) -> str:
    grade = (grade or "").strip()
    return grade.upper() if grade.upper() in PRESET_GRADES else grade


# ---------------------------------------------------------------- loading


def _stall(ctx: TenantContext, *, lock: bool = False) -> Stall:
    return get_stall(ctx, lock=lock)


def get_product(ctx: TenantContext, public_id: str, *, lock: bool = False) -> tuple[Stall, Product]:
    stall = _stall(ctx)
    query = select(Product).where(
        Product.public_id == public_id,
        Product.tenant_id == ctx.tenant_id,
        Product.stall_id == stall.id,
    )
    if lock:
        query = query.with_for_update()
    product = db.session.execute(query).scalar_one_or_none()
    if product is None:
        raise ProductNotFound()
    return stall, product


def _usable_species(public_id: str) -> FishSpecies:
    row = db.session.execute(
        select(FishSpecies, Category.is_active)
        .join(Category, Category.id == FishSpecies.category_id)
        .where(FishSpecies.public_id == public_id)
    ).first()
    if row is None:
        raise SpeciesNotFound()
    species, category_active = row
    if not category_active:
        raise CategoryInactive()
    if not species.is_active:
        raise SpeciesInactive()
    return species


# ---------------------------------------------------------------- quantities


def _to_stock_units(value: Decimal | None, unit: str, field: str) -> int | None:
    """kg -> grams for weighed products; whole numbers for pieces and packs."""
    if value is None:
        return None
    if unit == StockUnit.GRAMS:
        return int(value * 1000)  # at most 3 dp: exact
    if value != value.to_integral_value():
        raise _field_error(field, "Pieces and packs must be whole numbers.")
    return int(value)


def _from_stock_units(value: int | None, unit: str) -> Decimal | None:
    if value is None:
        return None
    return Decimal(value) / 1000 if unit == StockUnit.GRAMS else Decimal(value)


def _net_ready(product_id: int | None) -> bool:
    """BR-M04-5: a NET-basis product needs an active preparation option with yield
    below 100% (configured under /stall/products/<id>/preparations)."""
    if product_id is None:
        return False
    return (
        db.session.execute(
            select(ProductPreparation.id).where(
                ProductPreparation.product_id == product_id,
                ProductPreparation.is_active.is_(True),
                ProductPreparation.expected_yield_pct < 100,
            )
        ).first()
        is not None
    )


def _resolve(state: dict, product_id: int | None = None) -> dict:
    """Validate a complete product state (kg/pieces) and return DB column values."""
    sale_unit = state["sale_unit"]
    unit = stock_unit_for(sale_unit)
    if state["billing_basis"] == BillingBasis.NET and not _net_ready(product_id):
        # BR-M04-5: a new product has no options yet, so it is created GROSS and switched
        # to NET once a cleaning option with yield < 100% exists.
        raise NetRequiresPreparation()
    min_qty = _to_stock_units(state["min_qty"], unit, "min_qty")
    step = _to_stock_units(state["qty_step"], unit, "qty_step")
    max_qty = _to_stock_units(state["max_qty_per_order"], unit, "max_qty_per_order")
    low = _to_stock_units(state["low_stock_threshold_qty"], unit, "low_stock_threshold_qty")
    if min_qty % step:
        suggestion = _from_stock_units((min_qty // step or 1) * step, unit)
        raise StepMismatch(details={"fields": {"min_qty": [f"Try {suggestion}."]}})
    if max_qty is not None:
        if max_qty < min_qty:
            raise _field_error("max_qty_per_order", "Must be at least the minimum quantity.")
        cap = int(MAX_ORDER_KG * 1000) if unit == StockUnit.GRAMS else MAX_ORDER_PIECES
        if max_qty > cap:
            raise _field_error("max_qty_per_order", "Above the platform limit per order.")
    piece_g = pack_g = None
    if sale_unit == SaleUnit.PIECE_WEIGHED:
        piece = state["approx_piece_weight_kg"]
        if piece is None or not (PIECE_WEIGHT_KG[0] <= piece <= PIECE_WEIGHT_KG[1]):
            raise _field_error(
                "approx_piece_weight_kg", "Enter the approximate weight per piece (0.010-20 kg)."
            )
        piece_g = int(piece * 1000)
    if sale_unit == SaleUnit.PACK:
        pack = state["pack_net_weight_kg"]
        if pack is None or not (PACK_WEIGHT_KG[0] <= pack <= PACK_WEIGHT_KG[1]):
            raise _field_error("pack_net_weight_kg", "Enter the net weight per pack (0.010-50 kg).")
        pack_g = int(pack * 1000)
    return {
        "sale_unit": sale_unit,
        "billing_basis": state["billing_basis"],
        "stock_unit": unit,
        "min_qty": min_qty,
        "qty_step": step,
        "max_qty_per_order": max_qty,
        "low_stock_threshold_qty": low,
        "approx_piece_weight_g": piece_g,
        "pack_net_weight_g": pack_g,
    }


def _current_state(product: Product) -> dict:
    unit = product.stock_unit
    return {
        "sale_unit": product.sale_unit,
        "billing_basis": product.billing_basis,
        "min_qty": _from_stock_units(product.min_qty, unit),
        "qty_step": _from_stock_units(product.qty_step, unit),
        "max_qty_per_order": _from_stock_units(product.max_qty_per_order, unit),
        "low_stock_threshold_qty": _from_stock_units(product.low_stock_threshold_qty, unit),
        "approx_piece_weight_kg": _from_stock_units(product.approx_piece_weight_g, StockUnit.GRAMS),
        "pack_net_weight_kg": _from_stock_units(product.pack_net_weight_g, StockUnit.GRAMS),
    }


def _apply_defaults(state: dict) -> dict:
    default_min, default_step = DEFAULT_QTY[stock_unit_for(state["sale_unit"])]
    if state["qty_step"] is None:
        state["qty_step"] = default_step
    if state["min_qty"] is None:
        state["min_qty"] = max(default_min, state["qty_step"])
    return state


# ---------------------------------------------------------------- translations


def _write_translations(product: Product, data: dict) -> None:
    for loc in ("en", "ml"):
        keys = [k for k in (f"display_name_{loc}", f"description_{loc}") if k in data]
        if not keys:
            continue
        row = db.session.get(ProductTranslation, (product.id, loc))
        if row is None:
            row = ProductTranslation(product_id=product.id, locale=loc)
            db.session.add(row)
        if f"display_name_{loc}" in data:
            row.display_name = data[f"display_name_{loc}"]
        if f"description_{loc}" in data:
            row.description = data[f"description_{loc}"]
        if row.display_name is None and row.description is None:
            if row in db.session.new:
                db.session.expunge(row)
            else:
                db.session.delete(row)


def _duplicate_of(
    stall_id: int, species_id: int, grade: str, form: str, exclude_id: int | None = None
) -> Product | None:
    query = select(Product).where(
        Product.stall_id == stall_id,
        Product.species_id == species_id,
        Product.size_grade == grade,
        Product.form == form,
    )
    if exclude_id is not None:
        query = query.where(Product.id != exclude_id)
    return db.session.execute(query).scalars().first()


def _duplicate_error(existing: Product) -> ProductDuplicate:
    return ProductDuplicate(details={"existing_product_id": existing.public_id})


def _has_stock_history(product: Product) -> bool:
    from app.modules.inventory.models import InventoryBatch

    return (
        db.session.execute(
            select(InventoryBatch.id).where(InventoryBatch.product_id == product.id).limit(1)
        ).first()
        is not None
    )


# ---------------------------------------------------------------- create / update


def create_product(ctx: TenantContext, actor: User, data: dict) -> dict:
    stall = _stall(ctx, lock=True)
    species = _usable_species(data["species"])
    grade = normalize_grade(data["size_grade"])
    existing = _duplicate_of(stall.id, species.id, grade, data["form"])
    if existing is not None:
        raise _duplicate_error(existing)
    state = _apply_defaults(
        {
            "sale_unit": data["sale_unit"] or species.default_sale_unit,  # "Add from species"
            "billing_basis": data["billing_basis"],
            **{k: data[k] for k in QTY_FIELDS},
            "approx_piece_weight_kg": data["approx_piece_weight_kg"],
            "pack_net_weight_kg": data["pack_net_weight_kg"],
        }
    )
    product = Product(
        tenant_id=ctx.tenant_id,
        stall_id=stall.id,
        species_id=species.id,
        size_grade=grade,
        form=data["form"],
        show_online=data["show_online"],
        sell_walkin=data["sell_walkin"],
        sort_order=data["sort_order"],
        **_resolve(state),
    )
    db.session.add(product)
    try:
        db.session.flush()
    except IntegrityError as exc:  # concurrent create of the same identity
        db.session.rollback()
        existing = _duplicate_of(stall.id, species.id, grade, data["form"])
        if existing is not None:
            raise _duplicate_error(existing) from exc
        raise
    _write_translations(product, data)
    db.session.flush()
    payload = product_payload(product)
    _audit(
        ctx,
        actor,
        "catalog.product_created",
        product,
        after={
            "species": payload["species"]["id"],
            "size_grade": product.size_grade,
            "form": product.form,
            "sale_unit": product.sale_unit,
        },
    )
    db.session.commit()
    return payload


def update_product(ctx: TenantContext, actor: User, public_id: str, data: dict) -> dict:
    stall, product = get_product(ctx, public_id, lock=True)
    before = product_payload(product)
    if product.is_locked:
        changed = [f for f in LOCKED_FIELDS if f in data and data[f] != getattr(product, f)]
        if changed:
            raise ProductLockedField(details={"fields": changed})

    grade = normalize_grade(data["size_grade"]) if "size_grade" in data else product.size_grade
    form = data.get("form", product.form)
    if (grade, form) != (product.size_grade, product.form):
        existing = _duplicate_of(stall.id, product.species_id, grade, form, exclude_id=product.id)
        if existing is not None:
            raise _duplicate_error(existing)

    state = _current_state(product)
    unit_changed = "sale_unit" in data and stock_unit_for(data["sale_unit"]) != product.stock_unit
    if unit_changed and _has_stock_history(product):
        # Stock is counted in the product's unit (grams or pieces): it can't switch once
        # batches exist.
        raise ProductLockedField(details={"fields": ["sale_unit"], "reason": "STOCK_EXISTS"})
    if unit_changed:
        # Quantities in the old unit are meaningless in the new one: reset unless re-sent.
        for field in QTY_FIELDS:
            state[field] = None
    for field in (*LOCKED_FIELDS, *QTY_FIELDS, "approx_piece_weight_kg", "pack_net_weight_kg"):
        if field in data:
            state[field] = data[field]
    for name, value in _resolve(_apply_defaults(state), product.id).items():
        setattr(product, name, value)

    product.size_grade, product.form = grade, form
    for field in ("show_online", "sell_walkin", "sort_order"):
        if field in data:
            setattr(product, field, data[field])
    _write_translations(product, data)
    try:
        db.session.flush()
    except IntegrityError as exc:
        db.session.rollback()
        existing = _duplicate_of(stall.id, product.species_id, grade, form)
        if existing is not None:
            raise _duplicate_error(existing) from exc
        raise
    after = product_payload(product)
    changes = {k: after[k] for k in after if after[k] != before[k] and k != "updated_at"}
    if changes:
        _audit(
            ctx,
            actor,
            "catalog.product_updated",
            product,
            before={k: before[k] for k in changes},
            after=changes,
        )
    db.session.commit()
    return after


def set_product_active(ctx: TenantContext, actor: User, public_id: str, active: bool) -> dict:
    """Deactivation hides a product instead of deleting it (BR-M04-4)."""
    _, product = get_product(ctx, public_id, lock=True)
    if product.is_active != active:
        if active:
            # Reactivating needs a species customers can still find.
            row = db.session.execute(
                select(FishSpecies.is_active, Category.is_active)
                .join(Category, Category.id == FishSpecies.category_id)
                .where(FishSpecies.id == product.species_id)
            ).one()
            if not row[1]:
                raise CategoryInactive()
            if not row[0]:
                raise SpeciesInactive()
        product.is_active = active
        _audit(ctx, actor, "catalog.product_" + ("activated" if active else "deactivated"), product)
        db.session.commit()
    return product_payload(product)


# ---------------------------------------------------------------- search and filter


def list_products(ctx: TenantContext, query: dict) -> dict:
    stall = _stall(ctx)
    stmt = (
        select(Product)
        .join(FishSpecies, FishSpecies.id == Product.species_id)
        .join(Category, Category.id == FishSpecies.category_id)
        .where(Product.tenant_id == ctx.tenant_id, Product.stall_id == stall.id)
    )
    if query["status"] != "all":
        stmt = stmt.where(Product.is_active.is_(query["status"] == "active"))
    for field in ("show_online", "sell_walkin"):
        if query.get(field) is not None:
            stmt = stmt.where(getattr(Product, field).is_(query[field]))
    for field in ("sale_unit", "form"):
        if query.get(field):
            stmt = stmt.where(getattr(Product, field) == query[field])
    if query.get("size_grade"):
        stmt = stmt.where(Product.size_grade == normalize_grade(query["size_grade"]))
    if query.get("category"):
        stmt = stmt.where(Category.code == query["category"])
    if query.get("species"):
        stmt = stmt.where(FishSpecies.public_id == query["species"])
    if query.get("q"):
        norm = normalize_term(query["q"])
        if not norm:
            return {"products": [], "has_more": False}
        prefix = escape_like(norm)
        species_match = exists().where(
            SpeciesSearchTerm.species_id == Product.species_id,
            or_(
                SpeciesSearchTerm.term_norm.like(f"{prefix}%"),
                SpeciesSearchTerm.term_norm.like(f"% {prefix}%"),
            ),
        )
        override_match = exists().where(
            ProductTranslation.product_id == Product.id,
            ProductTranslation.display_name.like(f"%{escape_like(query['q'].strip())}%"),
        )
        stmt = stmt.where(or_(species_match, override_match))
    stmt = stmt.order_by(Product.sort_order, Category.sort_order, Product.id)
    rows = list(
        db.session.execute(stmt.limit(query["limit"] + 1).offset(query["offset"])).scalars()
    )
    has_more = len(rows) > query["limit"]
    counts = dict(
        db.session.execute(
            select(Product.is_active, func.count())
            .where(Product.tenant_id == ctx.tenant_id, Product.stall_id == stall.id)
            .group_by(Product.is_active)
        ).all()
    )
    return {
        "products": products_payload(rows[: query["limit"]]),
        "has_more": has_more,
        "counts": {"active": counts.get(True, 0), "inactive": counts.get(False, 0)},
    }


def product_detail(ctx: TenantContext, public_id: str) -> dict:
    _, product = get_product(ctx, public_id)
    return product_payload(product)


# ---------------------------------------------------------------- photos


def _photo_rows(product_id: int) -> list[ProductPhoto]:
    return list(
        db.session.execute(
            select(ProductPhoto)
            .where(ProductPhoto.product_id == product_id)
            .order_by(ProductPhoto.sort_order, ProductPhoto.id)
        ).scalars()
    )


def add_photo(ctx: TenantContext, actor: User, public_id: str, data: bytes) -> dict:
    stall, product = get_product(ctx, public_id, lock=True)
    photos = _photo_rows(product.id)
    limit = current_app.config["MAX_PRODUCT_PHOTOS"]
    if len(photos) >= limit:
        raise ProductPhotoLimitReached(details={"max": limit})
    media = store_tenant_image(ctx, actor, data, folder="products")
    try:
        db.session.add(
            ProductPhoto(
                tenant_id=ctx.tenant_id,
                stall_id=stall.id,
                product_id=product.id,
                media_id=media.id,
                sort_order=max((p.sort_order for p in photos), default=0) + 1,
            )
        )
        _audit(ctx, actor, "catalog.product_photo_added", product, after={"media": media.public_id})
        db.session.commit()
    except Exception:
        db.session.rollback()
        get_storage().delete(media.storage_key)
        raise
    return product_payload(product)


def delete_photo(ctx: TenantContext, actor: User, public_id: str, media_public_id: str) -> None:
    _, product = get_product(ctx, public_id, lock=True)
    row = db.session.execute(
        select(ProductPhoto, Media)
        .join(Media, Media.id == ProductPhoto.media_id)
        .where(
            ProductPhoto.product_id == product.id,
            ProductPhoto.tenant_id == ctx.tenant_id,
            Media.public_id == media_public_id,
        )
    ).first()
    if row is None:
        raise ProductNotFound("Photo not found.")
    photo, media = row
    key = media.storage_key
    db.session.delete(photo)
    db.session.flush()
    db.session.delete(media)
    _audit(ctx, actor, "catalog.product_photo_removed", product, before={"media": media_public_id})
    db.session.commit()
    get_storage().delete(key)
