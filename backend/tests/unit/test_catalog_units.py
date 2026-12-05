"""Bilingual text rules and catalog request validation (no database)."""

from decimal import Decimal

import pytest
from marshmallow import ValidationError

from app.modules.catalog.models import SaleUnit, StockUnit, stock_unit_for
from app.modules.catalog.schemas import (
    CategoryCreateSchema,
    ProductSchema,
    ProductUpdateSchema,
    SpeciesSchema,
)
from app.modules.catalog.serializers import default_display_name, grade_label, qty_out
from app.modules.catalog.text import nfc, normalize_term, script_locale

ULID = "01JBZ3M5Q8W4E2R6T7Y9V0A1BP"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Ayala", "ayala"),
        ("  CHAALA!! ", "chaala"),
        ("Indian   mackerel", "indian mackerel"),
        ("Sardiné", "sardine"),  # Latin diacritics removed
        ("Oil-sardine", "oil sardine"),
        ("അയല", "അയല"),  # Malayalam vowel signs kept
        ("ചെമ്മീൻ", "ചെമ്മീൻ"),
    ],
)
def test_normalize_term(raw, expected):
    assert normalize_term(raw) == expected


def test_old_style_chillu_and_joiners_normalise_to_the_same_term():
    atomic = "ചെമ്മീൻ"  # ends with U+0D7B (atomic chillu)
    legacy = "ചെമ്മീന്‍"  # NA + VIRAMA + ZWJ
    assert nfc(legacy) == atomic
    assert normalize_term(legacy) == normalize_term(atomic)
    assert normalize_term("അയ‌ല") == "അയല"


def test_malayalam_vowel_signs_are_not_folded():
    assert normalize_term("മത്തി") != normalize_term("മതി")


def test_script_locale():
    assert script_locale("ചാള") == "ml"
    assert script_locale("Chaala") == "en"


def test_stock_unit_follows_sale_unit():
    assert stock_unit_for(SaleUnit.KG) == StockUnit.GRAMS
    assert stock_unit_for(SaleUnit.PIECE_WEIGHED) == StockUnit.GRAMS
    assert stock_unit_for(SaleUnit.PIECE_FIXED) == StockUnit.PIECES
    assert stock_unit_for(SaleUnit.PACK) == StockUnit.PIECES


def test_quantity_output_formats():
    assert qty_out(250, StockUnit.GRAMS) == "0.250"
    assert qty_out(5000, StockUnit.GRAMS) == "5.000"
    assert qty_out(2, StockUnit.PIECES) == "2"
    assert qty_out(None, StockUnit.GRAMS) is None


def test_default_display_name_uses_species_and_grade():
    names = default_display_name({"en": "Ayala", "ml": "അയല"}, "MEDIUM")
    assert names == {"en": "Ayala — Medium", "ml": "അയല — ഇടത്തരം"}
    assert default_display_name({"en": "Ayala", "ml": None}, "")["ml"] == "Ayala"
    assert grade_label("20-30/kg") == {"en": "20-30/kg", "ml": "20-30/kg"}


# ---------------------------------------------------------------- schemas


def test_category_names_must_use_the_right_script():
    schema = CategoryCreateSchema()
    ok = schema.load({"code": "SEA_FISH", "name_en": "Sea fish", "name_ml": "കടൽ മീൻ"})
    assert ok["sort_order"] == 0
    with pytest.raises(ValidationError) as exc:
        schema.load({"code": "SEA_FISH", "name_en": "കടൽ", "name_ml": "Sea fish"})
    assert set(exc.value.messages) == {"name_en", "name_ml"}
    with pytest.raises(ValidationError) as exc:
        schema.load({"code": "sea fish", "name_en": "Sea fish", "name_ml": "കടൽ മീൻ"})
    assert "code" in exc.value.messages


def test_species_schema_limits_aliases_and_strips_html():
    schema = SpeciesSchema()
    data = schema.load(
        {"category": "SEA_FISH", "name_en": "<b>Ayala</b>", "name_ml": "അയല", "aliases": []}
    )
    assert data["name_en"] == "Ayala" and data["default_sale_unit"] == "KG"
    with pytest.raises(ValidationError) as exc:
        schema.load(
            {
                "category": "SEA_FISH",
                "name_en": "Ayala",
                "name_ml": "അയല",
                "aliases": [f"alias {i}" for i in range(21)],
            }
        )
    assert "aliases" in exc.value.messages


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("min_qty", "0.2505"),  # more than 3 decimal places
        ("min_qty", 0),
        ("min_qty", -1),
        ("qty_step", "abc"),
        ("qty_step", True),
        ("max_qty_per_order", "1e9"),
    ],
)
def test_product_quantities_are_validated(field, value):
    with pytest.raises(ValidationError) as exc:
        ProductSchema().load({"species": ULID, field: value})
    assert field in exc.value.messages


def test_product_schema_defaults_and_rejects_unknown_fields():
    data = ProductSchema().load({"species": ULID, "min_qty": "0.5"})
    assert data["min_qty"] == Decimal("0.5")
    assert data["form"] == "FRESH" and data["billing_basis"] == "GROSS"
    assert data["sale_unit"] is None  # filled from the species default
    with pytest.raises(ValidationError) as exc:
        ProductSchema().load({"species": ULID, "tenant_id": 2, "stall_id": 3})
    assert {"tenant_id", "stall_id"} <= set(exc.value.messages)


def test_product_update_cannot_change_species_and_ml_name_needs_malayalam():
    with pytest.raises(ValidationError) as exc:
        ProductUpdateSchema().load({"species": ULID}, partial=True)
    assert "species" in exc.value.messages
    assert ProductUpdateSchema().load({}, partial=True) == {}
    with pytest.raises(ValidationError):
        ProductUpdateSchema().load({"display_name_ml": "Ayala"}, partial=True)
    loaded = ProductUpdateSchema().load({"display_name_ml": "KFC അയല"}, partial=True)
    assert loaded["display_name_ml"] == "KFC അയല"  # brand words allowed in overrides
    with pytest.raises(ValidationError):
        ProductUpdateSchema().load({"form": "FROZEN"}, partial=True)  # R1: FRESH, DRIED
