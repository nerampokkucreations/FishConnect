"""Request schemas for the catalog (SRS M04/M05 required fields and validation)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from marshmallow import ValidationError, fields, validate

from app.core.validation import BaseSchema
from app.modules.catalog.models import BillingBasis, Form, SaleUnit
from app.modules.catalog.text import has_latin_letter, has_malayalam_letter, nfc
from app.modules.stalls.schemas import Name, PlainText

ULID = validate.Regexp(r"^[0-9A-HJKMNP-TV-Z]{26}$", error="Not a valid ID.")
CATEGORY_CODE = validate.Regexp(
    r"^[A-Z][A-Z0-9_]{1,39}$", error="Use 2-40 capital letters, digits or underscores."
)
PRESET_GRADES = ("SMALL", "MEDIUM", "LARGE", "JUMBO")


class EnglishText(Name):
    """English master-data name: Latin script, no Malayalam (M05 validation)."""

    def _deserialize(self, value, attr, data, **kwargs):
        text = nfc(super()._deserialize(value, attr, data, **kwargs))
        if has_malayalam_letter(text) or not has_latin_letter(text):
            raise ValidationError("Use English (Latin) letters.")
        return text


class MalayalamText(Name):
    """Malayalam master-data name: Malayalam script, digits, spaces and punctuation only."""

    def _deserialize(self, value, attr, data, **kwargs):
        text = nfc(super()._deserialize(value, attr, data, **kwargs))
        if has_latin_letter(text) or not has_malayalam_letter(text):
            raise ValidationError("Use Malayalam script.")
        return text


class MalayalamLabel(Name):
    """Stall-entered Malayalam name: must contain Malayalam; Latin brand words are allowed."""

    def _deserialize(self, value, attr, data, **kwargs):
        text = nfc(super()._deserialize(value, attr, data, **kwargs))
        if not has_malayalam_letter(text):
            raise ValidationError("Use Malayalam script.")
        return text


class NfcText(PlainText):
    def _deserialize(self, value, attr, data, **kwargs):
        text = super()._deserialize(value, attr, data, **kwargs)
        return nfc(text) if text else text


class Quantity(fields.Field):
    """A positive decimal with at most 3 decimal places (kg to the gram, or whole pieces).
    Accepts JSON numbers or strings; rejects rather than rounds extra precision."""

    def _deserialize(self, value, attr, data, **kwargs):
        if isinstance(value, bool):
            raise ValidationError("Enter a number.")
        try:
            number = Decimal(str(value).strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValidationError("Enter a number.") from exc
        if not number.is_finite() or number <= 0:
            raise ValidationError("Must be greater than 0.")
        if number.as_tuple().exponent < -3:
            raise ValidationError("Use at most 3 decimal places.")
        if number > 100_000:
            raise ValidationError("Too large.")
        return number


# ---------------------------------------------------------------- master data (super admin)


class CategoryCreateSchema(BaseSchema):
    code = fields.String(required=True, validate=CATEGORY_CODE)
    name_en = EnglishText(required=True, validate=validate.Length(min=2, max=80))
    name_ml = MalayalamText(required=True, validate=validate.Length(min=1, max=80))
    sort_order = fields.Integer(load_default=0, strict=True, validate=validate.Range(0, 9999))


class CategoryUpdateSchema(BaseSchema):
    name_en = EnglishText(validate=validate.Length(min=2, max=80))
    name_ml = MalayalamText(validate=validate.Length(min=1, max=80))
    sort_order = fields.Integer(strict=True, validate=validate.Range(0, 9999))


class SpeciesSchema(BaseSchema):
    """Create (all required fields) or PATCH (partial) a species."""

    category = fields.String(required=True, validate=CATEGORY_CODE)
    name_en = EnglishText(required=True, validate=validate.Length(min=2, max=80))
    name_ml = MalayalamText(required=True, validate=validate.Length(min=1, max=80))
    description_en = NfcText(load_default=None, allow_none=True, validate=validate.Length(max=500))
    description_ml = NfcText(load_default=None, allow_none=True, validate=validate.Length(max=500))
    scientific_name = Name(
        load_default=None,
        allow_none=True,
        validate=[
            validate.Length(min=3, max=120),
            validate.Regexp(r"^[A-Za-z][A-Za-z .()-]*$", error="Use Latin letters."),
        ],
    )
    default_sale_unit = fields.String(
        load_default=SaleUnit.KG, validate=validate.OneOf(SaleUnit.ALL)
    )
    seasonality_note = NfcText(
        load_default=None, allow_none=True, validate=validate.Length(max=255)
    )
    # Local and regional names in either script (BR-M05-4); the script decides the locale.
    aliases = fields.List(
        Name(validate=validate.Length(min=2, max=40)),
        load_default=list,
        validate=validate.Length(max=20),
    )


class SpeciesSearchSchema(BaseSchema):
    q = fields.String(load_default=None, validate=validate.Length(min=1, max=40))
    category = fields.String(load_default=None, validate=CATEGORY_CODE)
    limit = fields.Integer(load_default=20, validate=validate.Range(min=1, max=100))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0, max=10_000))


class AdminSpeciesSearchSchema(SpeciesSearchSchema):
    include_inactive = fields.Boolean(load_default=False)


# ---------------------------------------------------------------- stall products


class ProductSchema(BaseSchema):
    """Create a product. PATCH uses ProductUpdateSchema (same fields, no species, partial).

    Quantities are in kg for weighed units (KG, PIECE_WEIGHED) and in whole pieces or packs
    for counted units (PIECE_FIXED, PACK). The sale unit defaults to the species default.
    """

    species = fields.String(required=True, validate=ULID)
    size_grade = Name(load_default="", validate=validate.Length(max=30))
    form = fields.String(load_default=Form.FRESH, validate=validate.OneOf(Form.R1))
    sale_unit = fields.String(load_default=None, validate=validate.OneOf(SaleUnit.ALL))
    billing_basis = fields.String(
        load_default=BillingBasis.GROSS,
        validate=validate.OneOf([BillingBasis.GROSS, BillingBasis.NET]),
    )
    min_qty = Quantity(load_default=None, allow_none=True)
    qty_step = Quantity(load_default=None, allow_none=True)
    max_qty_per_order = Quantity(load_default=None, allow_none=True)
    approx_piece_weight_kg = Quantity(load_default=None, allow_none=True)
    pack_net_weight_kg = Quantity(load_default=None, allow_none=True)
    low_stock_threshold_qty = Quantity(load_default=None, allow_none=True)
    show_online = fields.Boolean(load_default=True)
    sell_walkin = fields.Boolean(load_default=True)
    sort_order = fields.Integer(load_default=0, strict=True, validate=validate.Range(0, 9999))
    display_name_en = Name(load_default=None, allow_none=True, validate=validate.Length(2, 100))
    display_name_ml = MalayalamLabel(
        load_default=None, allow_none=True, validate=validate.Length(1, 100)
    )
    description_en = NfcText(load_default=None, allow_none=True, validate=validate.Length(max=500))
    description_ml = NfcText(load_default=None, allow_none=True, validate=validate.Length(max=500))


class ProductUpdateSchema(ProductSchema):
    class Meta(ProductSchema.Meta):
        exclude = ("species",)


class ProductListSchema(BaseSchema):
    q = fields.String(load_default=None, validate=validate.Length(min=1, max=40))
    category = fields.String(load_default=None, validate=CATEGORY_CODE)
    species = fields.String(load_default=None, validate=ULID)
    status = fields.String(
        load_default="all", validate=validate.OneOf(["active", "inactive", "all"])
    )
    show_online = fields.Boolean(load_default=None, allow_none=True)
    sell_walkin = fields.Boolean(load_default=None, allow_none=True)
    sale_unit = fields.String(load_default=None, validate=validate.OneOf(SaleUnit.ALL))
    form = fields.String(load_default=None, validate=validate.OneOf(Form.ALL))
    size_grade = fields.String(load_default=None, validate=validate.Length(min=1, max=30))
    limit = fields.Integer(load_default=50, validate=validate.Range(min=1, max=100))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0, max=10_000))
