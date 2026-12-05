"""Platform master data: categories and the species master (SRS M04-F1/F2, M05-F2/F4).

Only super admins change master data (BR-M04-8); anyone may read active entries. Nothing is
seeded in code - the catalogue is entered through these services.
"""

from __future__ import annotations

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError

from app.core.errors import ValidationFailed
from app.extensions import db
from app.modules.auth.models import PlatformRole, User
from app.modules.catalog.errors import (
    CategoryExists,
    CategoryInactive,
    CategoryNotFound,
    SpeciesExists,
    SpeciesNotFound,
)
from app.modules.catalog.models import (
    Category,
    CategoryTranslation,
    FishSpecies,
    FishSpeciesTranslation,
    SpeciesSearchTerm,
)
from app.modules.catalog.serializers import (
    category_names,
    category_payload,
    species_list_payload,
    species_payload,
)
from app.modules.catalog.text import normalize_term, script_locale
from app.modules.images.models import Media
from app.modules.images.services import store_platform_image
from app.modules.images.storage import get_storage
from app.modules.platform.audit import write_audit


def _audit(
    actor: User, action: str, entity_type: str, entity_id: int, public_id: str | None, **kwargs
) -> None:
    write_audit(
        action,
        entity_type=entity_type,
        entity_id=entity_id,
        entity_public_id=public_id,
        actor_user_id=actor.id,
        actor_role=PlatformRole.SUPER_ADMIN,
        **kwargs,
    )


def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ---------------------------------------------------------------- categories


def get_category(code: str, *, lock: bool = False) -> Category:
    query = select(Category).where(Category.code == code)
    if lock:
        query = query.with_for_update()
    category = db.session.execute(query).scalar_one_or_none()
    if category is None:
        raise CategoryNotFound()
    return category


def list_categories(*, include_inactive: bool = False) -> list[dict]:
    query = select(Category).order_by(Category.sort_order, Category.code)
    if not include_inactive:
        query = query.where(Category.is_active.is_(True))
    rows = list(db.session.execute(query).scalars())
    names = category_names([c.id for c in rows])
    return [category_payload(c, names.get(c.id, {})) for c in rows]


def _set_category_names(category: Category, data: dict) -> None:
    for loc in ("en", "ml"):
        value = data.get(f"name_{loc}")
        if value is None:
            continue
        row = db.session.get(CategoryTranslation, (category.id, loc))
        if row is None:
            db.session.add(CategoryTranslation(category_id=category.id, locale=loc, name=value))
        else:
            row.name = value


def create_category(actor: User, data: dict) -> dict:
    if db.session.execute(select(Category.id).where(Category.code == data["code"])).first():
        raise CategoryExists()
    category = Category(code=data["code"], sort_order=data["sort_order"])
    db.session.add(category)
    try:
        db.session.flush()
    except IntegrityError as exc:
        db.session.rollback()
        raise CategoryExists() from exc
    _set_category_names(category, data)
    _audit(
        actor,
        "catalog.category_created",
        "category",
        category.id,
        category.code,
        after={k: data[k] for k in ("code", "name_en", "name_ml", "sort_order")},
    )
    db.session.commit()
    return category_payload(category)


def update_category(actor: User, code: str, data: dict) -> dict:
    category = get_category(code, lock=True)
    before = category_payload(category)
    if "sort_order" in data:
        category.sort_order = data["sort_order"]
    _set_category_names(category, data)
    db.session.flush()
    after = category_payload(category)
    _audit(
        actor,
        "catalog.category_updated",
        "category",
        category.id,
        category.code,
        before=before,
        after=after,
    )
    db.session.commit()
    return after


def set_category_active(actor: User, code: str, active: bool) -> dict:
    """Deactivating hides the category and its species from species search and blocks new
    products for them. Existing stall products are not changed (BR-M04-4)."""
    category = get_category(code, lock=True)
    if category.is_active != active:
        category.is_active = active
        _audit(
            actor,
            "catalog.category_" + ("activated" if active else "deactivated"),
            "category",
            category.id,
            category.code,
        )
        db.session.commit()
    return category_payload(category)


# ---------------------------------------------------------------- species


def get_species(public_id: str, *, lock: bool = False) -> FishSpecies:
    query = select(FishSpecies).where(FishSpecies.public_id == public_id)
    if lock:
        query = query.with_for_update()
    species = db.session.execute(query).scalar_one_or_none()
    if species is None:
        raise SpeciesNotFound()
    return species


def _active_category(code: str) -> Category:
    category = get_category(code)
    if not category.is_active:
        raise CategoryInactive()
    return category


def _terms(name_en: str, name_ml: str, aliases: list[str]) -> list[SpeciesSearchTerm]:
    terms: dict[str, SpeciesSearchTerm] = {}
    bad: list[str] = []
    for text, locale, primary in [(name_en, "en", True), (name_ml, "ml", True)] + [
        (a, script_locale(a), False) for a in aliases
    ]:
        norm = normalize_term(text)
        if not norm:
            bad.append(text)
            continue
        if norm not in terms:  # aliases are unique within a species (BR-M05-4)
            terms[norm] = SpeciesSearchTerm(
                locale=locale, term=text, term_norm=norm[:80], is_primary=primary
            )
    if bad:
        raise ValidationFailed(details={"fields": {"aliases": ["Each alias needs letters."]}})
    return list(terms.values())


def _check_unique_name(name_en: str, exclude_id: int | None = None) -> None:
    query = select(SpeciesSearchTerm.species_id).where(
        SpeciesSearchTerm.term_norm == normalize_term(name_en),
        SpeciesSearchTerm.is_primary.is_(True),
        SpeciesSearchTerm.locale == "en",
    )
    if exclude_id is not None:
        query = query.where(SpeciesSearchTerm.species_id != exclude_id)
    if db.session.execute(query).first():
        raise SpeciesExists()


def _current_names(species_id: int) -> dict[str, FishSpeciesTranslation]:
    rows = db.session.execute(
        select(FishSpeciesTranslation).where(FishSpeciesTranslation.species_id == species_id)
    ).scalars()
    return {r.locale: r for r in rows}


def _write_species_text(species: FishSpecies, data: dict, aliases: list[str] | None) -> None:
    current = _current_names(species.id)
    for loc in ("en", "ml"):
        row = current.get(loc)
        if row is None:
            row = FishSpeciesTranslation(species_id=species.id, locale=loc)
            db.session.add(row)
            current[loc] = row
        if f"name_{loc}" in data:
            row.name = data[f"name_{loc}"]
        if f"description_{loc}" in data:
            row.description = data[f"description_{loc}"]
    if aliases is None:
        aliases = [
            t.term
            for t in db.session.execute(
                select(SpeciesSearchTerm)
                .where(
                    SpeciesSearchTerm.species_id == species.id,
                    SpeciesSearchTerm.is_primary.is_(False),
                )
                .order_by(SpeciesSearchTerm.id)
            ).scalars()
        ]
    terms = _terms(current["en"].name, current["ml"].name, aliases)
    db.session.execute(delete(SpeciesSearchTerm).where(SpeciesSearchTerm.species_id == species.id))
    for term in terms:
        term.species_id = species.id
        db.session.add(term)


def create_species(actor: User, data: dict) -> dict:
    category = _active_category(data["category"])
    _check_unique_name(data["name_en"])
    species = FishSpecies(
        category_id=category.id,
        scientific_name=data["scientific_name"],
        default_sale_unit=data["default_sale_unit"],
        seasonality_note=data["seasonality_note"],
    )
    db.session.add(species)
    db.session.flush()
    _write_species_text(species, data, data["aliases"])
    db.session.flush()
    payload = species_payload(species)
    _audit(
        actor,
        "catalog.species_created",
        "species",
        species.id,
        species.public_id,
        after={"name": payload["name"], "category": category.code, "aliases": payload["aliases"]},
    )
    db.session.commit()
    return payload


def update_species(actor: User, public_id: str, data: dict) -> dict:
    """Name changes don't alter history: orders snapshot names at placement (BR-M04-8)."""
    species = get_species(public_id, lock=True)
    before = species_payload(species)
    if "category" in data:
        species.category_id = _active_category(data["category"]).id
    if "name_en" in data:
        _check_unique_name(data["name_en"], exclude_id=species.id)
    for field in ("scientific_name", "default_sale_unit", "seasonality_note"):
        if field in data:
            setattr(species, field, data[field])
    _write_species_text(species, data, data.get("aliases"))
    db.session.flush()
    after = species_payload(species)
    _audit(
        actor,
        "catalog.species_updated",
        "species",
        species.id,
        species.public_id,
        before={k: before[k] for k in ("name", "aliases", "category")},
        after={k: after[k] for k in ("name", "aliases", "category")},
    )
    db.session.commit()
    return after


def set_species_active(actor: User, public_id: str, active: bool) -> dict:
    species = get_species(public_id, lock=True)
    if species.is_active != active:
        species.is_active = active
        _audit(
            actor,
            "catalog.species_" + ("activated" if active else "deactivated"),
            "species",
            species.id,
            species.public_id,
        )
        db.session.commit()
    return species_payload(species)


def set_species_image(actor: User, public_id: str, data: bytes) -> dict:
    species = get_species(public_id, lock=True)
    media = store_platform_image(actor, data, folder="species")
    old = db.session.get(Media, species.image_media_id) if species.image_media_id else None
    old_key = old.storage_key if old else None
    try:
        species.image_media_id = media.id
        db.session.flush()
        if old is not None:
            db.session.delete(old)
        _audit(
            actor,
            "catalog.species_image_set",
            "species",
            species.id,
            species.public_id,
            after={"media": media.public_id},
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        get_storage().delete(media.storage_key)
        raise
    if old_key:
        get_storage().delete(old_key)
    return species_payload(species)


def search_species(query: dict, *, include_inactive: bool = False) -> dict:
    """Bilingual prefix search over names and aliases (M05-F4): 'ayala', 'അയല' and
    'mackerel' (word prefix of 'Indian mackerel') find the same species."""
    stmt = select(FishSpecies).join(Category, Category.id == FishSpecies.category_id)
    if not include_inactive:
        stmt = stmt.where(FishSpecies.is_active.is_(True), Category.is_active.is_(True))
    if query.get("category"):
        stmt = stmt.where(Category.code == query["category"])
    if query.get("q"):
        norm = normalize_term(query["q"])
        if not norm:
            return {"species": [], "has_more": False}
        prefix = escape_like(norm)
        matches = select(SpeciesSearchTerm.species_id).where(
            or_(
                SpeciesSearchTerm.term_norm.like(f"{prefix}%"),
                SpeciesSearchTerm.term_norm.like(f"% {prefix}%"),
            )
        )
        stmt = stmt.where(FishSpecies.id.in_(matches))
    primary_en = (
        select(func.min(SpeciesSearchTerm.term_norm))
        .where(
            SpeciesSearchTerm.species_id == FishSpecies.id,
            SpeciesSearchTerm.is_primary.is_(True),
            SpeciesSearchTerm.locale == "en",
        )
        .scalar_subquery()
    )
    stmt = stmt.order_by(Category.sort_order, primary_en, FishSpecies.id)
    rows = list(
        db.session.execute(stmt.limit(query["limit"] + 1).offset(query["offset"])).scalars()
    )
    has_more = len(rows) > query["limit"]
    return {
        "species": species_list_payload(rows[: query["limit"]], full=include_inactive),
        "has_more": has_more,
    }


def species_is_public_image(media_id: int) -> bool:
    return (
        db.session.execute(
            select(FishSpecies.id).where(FishSpecies.image_media_id == media_id)
        ).first()
        is not None
    )
