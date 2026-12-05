"""JSON shapes for the catalog. Internal integer IDs and tenant IDs are never exposed:
categories are identified by ``code``, species and products by ``public_id``."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from sqlalchemy import select

from app.extensions import db
from app.modules.catalog.models import (
    Category,
    CategoryTranslation,
    FishSpecies,
    FishSpeciesTranslation,
    Product,
    ProductPhoto,
    ProductTranslation,
    SpeciesSearchTerm,
    StockUnit,
)
from app.modules.images.models import Media
from app.modules.images.services import media_url
from app.modules.stalls.serializers import iso

# Display labels for the preset size grades (UI vocabulary, not catalogue data).
GRADE_LABELS = {
    "SMALL": {"en": "Small", "ml": "ചെറുത്"},
    "MEDIUM": {"en": "Medium", "ml": "ഇടത്തരം"},
    "LARGE": {"en": "Large", "ml": "വലുത്"},
    "JUMBO": {"en": "Jumbo", "ml": "ജംബോ"},
}
LOCALES = ("en", "ml")


def _by_locale(rows, key) -> dict[int, dict[str, object]]:
    grouped: dict[int, dict[str, object]] = defaultdict(dict)
    for row in rows:
        grouped[getattr(row, key)][row.locale] = row
    return grouped


def category_names(ids: list[int]) -> dict[int, dict[str, str]]:
    if not ids:
        return {}
    rows = db.session.execute(
        select(CategoryTranslation).where(CategoryTranslation.category_id.in_(ids))
    ).scalars()
    return {
        cid: {loc: t.name for loc, t in tr.items()}
        for cid, tr in _by_locale(rows, "category_id").items()
    }


def category_payload(category: Category, names: dict[str, str] | None = None) -> dict:
    names = names if names is not None else category_names([category.id]).get(category.id, {})
    return {
        "code": category.code,
        "name": {"en": names.get("en"), "ml": names.get("ml") or names.get("en")},
        "sort_order": category.sort_order,
        "is_active": category.is_active,
    }


def species_translations(ids: list[int]) -> dict[int, dict[str, FishSpeciesTranslation]]:
    if not ids:
        return {}
    rows = db.session.execute(
        select(FishSpeciesTranslation).where(FishSpeciesTranslation.species_id.in_(ids))
    ).scalars()
    return _by_locale(rows, "species_id")


def species_aliases(ids: list[int]) -> dict[int, list[str]]:
    if not ids:
        return {}
    rows = db.session.execute(
        select(SpeciesSearchTerm)
        .where(SpeciesSearchTerm.species_id.in_(ids), SpeciesSearchTerm.is_primary.is_(False))
        .order_by(SpeciesSearchTerm.id)
    ).scalars()
    grouped: dict[int, list[str]] = defaultdict(list)
    for row in rows:
        grouped[row.species_id].append(row.term)
    return grouped


def species_list_payload(species_rows: list[FishSpecies], *, full: bool = False) -> list[dict]:
    ids = [s.id for s in species_rows]
    translations = species_translations(ids)
    aliases = species_aliases(ids) if full else {}
    categories = (
        {
            c.id: c
            for c in db.session.execute(
                select(Category).where(Category.id.in_({s.category_id for s in species_rows}))
            ).scalars()
        }
        if species_rows
        else {}
    )
    cat_names = category_names(list(categories))
    images = _media_ids([s.image_media_id for s in species_rows])
    out = []
    for s in species_rows:
        tr = translations.get(s.id, {})
        en, ml = tr.get("en"), tr.get("ml")
        item = {
            "id": s.public_id,
            "name": {"en": en.name if en else None, "ml": ml.name if ml else None},
            "category": category_payload(categories[s.category_id], cat_names.get(s.category_id)),
            "scientific_name": s.scientific_name,
            "default_sale_unit": s.default_sale_unit,
            "image_url": media_url(images.get(s.image_media_id)),
            "is_active": s.is_active,
        }
        if full:
            item.update(
                {
                    "description": {
                        "en": en.description if en else None,
                        "ml": ml.description if ml else None,
                    },
                    "seasonality_note": s.seasonality_note,
                    "aliases": aliases.get(s.id, []),
                    "updated_at": iso(s.updated_at),
                }
            )
        out.append(item)
    return out


def species_payload(species: FishSpecies, *, full: bool = True) -> dict:
    return species_list_payload([species], full=full)[0]


def _media_ids(ids) -> dict[int, str]:
    wanted = {i for i in ids if i}
    if not wanted:
        return {}
    return dict(
        db.session.execute(select(Media.id, Media.public_id).where(Media.id.in_(wanted))).all()
    )


# ---------------------------------------------------------------- products


def qty_out(value: int | None, stock_unit: str) -> str | None:
    """Grams -> '0.250' (kg); pieces -> '2'."""
    if value is None:
        return None
    if stock_unit == StockUnit.GRAMS:
        return f"{(Decimal(value) / 1000):.3f}"
    return str(value)


def grams_out(value: int | None) -> str | None:
    return None if value is None else f"{(Decimal(value) / 1000):.3f}"


def grade_label(grade: str) -> dict[str, str | None]:
    if not grade:
        return {"en": None, "ml": None}
    preset = GRADE_LABELS.get(grade)
    return dict(preset) if preset else {"en": grade, "ml": grade}


def default_display_name(species_names: dict[str, str | None], grade: str) -> dict[str, str]:
    """BR-M04-7: species name + grade label, e.g. 'Ayala — Medium' / 'അയല — ഇടത്തരം'."""
    label = grade_label(grade)
    out = {}
    for loc in LOCALES:
        base = species_names.get(loc) or species_names.get("en") or ""
        out[loc] = f"{base} — {label[loc]}" if label[loc] else base
    return out


def product_photos(product_ids: list[int]) -> dict[int, list[dict]]:
    if not product_ids:
        return {}
    rows = db.session.execute(
        select(ProductPhoto.product_id, Media)
        .join(Media, Media.id == ProductPhoto.media_id)
        .where(ProductPhoto.product_id.in_(product_ids))
        .order_by(ProductPhoto.sort_order, ProductPhoto.id)
    ).all()
    grouped: dict[int, list[dict]] = defaultdict(list)
    for product_id, media in rows:
        grouped[product_id].append(
            {
                "id": media.public_id,
                "url": media_url(media.public_id),
                "width": media.width,
                "height": media.height,
            }
        )
    return grouped


def products_payload(products: list[Product]) -> list[dict]:
    if not products:
        return []
    ids = [p.id for p in products]
    species_rows = {
        s.id: s
        for s in db.session.execute(
            select(FishSpecies).where(FishSpecies.id.in_({p.species_id for p in products}))
        ).scalars()
    }
    species_info = {s["id"]: s for s in species_list_payload(list(species_rows.values()))}
    overrides = _by_locale(
        db.session.execute(
            select(ProductTranslation).where(ProductTranslation.product_id.in_(ids))
        ).scalars(),
        "product_id",
    )
    photos = product_photos(ids)
    out = []
    for p in products:
        species = species_info[species_rows[p.species_id].public_id]
        tr = overrides.get(p.id, {})
        names = default_display_name(species["name"], p.size_grade)
        override = {loc: getattr(tr.get(loc), "display_name", None) for loc in LOCALES}
        display = {
            # Fallback order (M05-F3): product override -> species name (+ grade) -> English.
            "en": override["en"] or names["en"],
            "ml": override["ml"] or names["ml"] or override["en"] or names["en"],
        }
        unit = p.stock_unit
        product_photo_list = photos.get(p.id, [])
        out.append(
            {
                "id": p.public_id,
                "display_name": display,
                "name_override": override,
                "description": {loc: getattr(tr.get(loc), "description", None) for loc in LOCALES},
                "species": {
                    "id": species["id"],
                    "name": species["name"],
                    "category": species["category"],
                    "is_active": species["is_active"],
                },
                "size_grade": p.size_grade or None,
                "grade_label": grade_label(p.size_grade),
                "form": p.form,
                "sale_unit": p.sale_unit,
                "billing_basis": p.billing_basis,
                "stock_unit": unit,
                "min_qty": qty_out(p.min_qty, unit),
                "qty_step": qty_out(p.qty_step, unit),
                "max_qty_per_order": qty_out(p.max_qty_per_order, unit),
                "approx_piece_weight_kg": grams_out(p.approx_piece_weight_g),
                "pack_net_weight_kg": grams_out(p.pack_net_weight_g),
                "low_stock_threshold_qty": qty_out(p.low_stock_threshold_qty, unit),
                "show_online": p.show_online,
                "sell_walkin": p.sell_walkin,
                "is_active": p.is_active,
                "is_locked": p.is_locked,
                "sort_order": p.sort_order,
                "photos": product_photo_list,
                # The species photo is used when the product has none (SRS M04 journey).
                "image_url": (
                    product_photo_list[0]["url"] if product_photo_list else species["image_url"]
                ),
                "created_at": iso(p.created_at),
                "updated_at": iso(p.updated_at),
            }
        )
    return out


def product_payload(product: Product) -> dict:
    return products_payload([product])[0]
