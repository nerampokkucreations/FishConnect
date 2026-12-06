"""Request schemas for prices, preparation styles and preparation options (SRS M09/M10).

Prices are rupees with at most 2 decimal places (strings or JSON numbers). Values <= 0 and
above the cap are refused by the service with PRICE_INVALID. Quantities are integers:
grams in the product's billing basis (gross or net) or whole pieces.
"""

from __future__ import annotations

from decimal import Decimal

from marshmallow import ValidationError, fields, validate, validates_schema

from app.core.validation import BaseSchema
from app.modules.catalog.schemas import CATEGORY_CODE, ULID, EnglishText, MalayalamText
from app.modules.pricing.models import ChargeType
from app.modules.purchasing.schemas import MAX_QTY, Money
from app.modules.stalls.schemas import Name, PlainText

MAX_PRICE_ITEMS = 200


class Percent(Money):
    """A percentage, 0-100, with at most 2 decimal places."""

    def __init__(self, **kwargs):
        super().__init__(maximum=Decimal(100), **kwargs)


def _unique(items: list[dict], key: str, field: str) -> None:
    seen = set()
    for item in items:
        if item[key] in seen:
            raise ValidationError(f"{item[key]} appears more than once.", field)
        seen.add(item[key])


# ---------------------------------------------------------------- styles (super admin)


class StyleCreateSchema(BaseSchema):
    code = fields.String(required=True, validate=CATEGORY_CODE)
    name_en = EnglishText(required=True, validate=validate.Length(min=2, max=80))
    name_ml = MalayalamText(required=True, validate=validate.Length(min=1, max=80))
    description_en = PlainText(
        load_default=None, allow_none=True, validate=validate.Length(max=300)
    )
    description_ml = PlainText(
        load_default=None, allow_none=True, validate=validate.Length(max=300)
    )
    is_whole = fields.Boolean(load_default=False)
    default_yield_pct = Percent(load_default=None, allow_none=True)
    sort_order = fields.Integer(load_default=0, strict=True, validate=validate.Range(0, 9999))

    @validates_schema
    def _yield(self, data, **_):
        _check_style_yield(data, data.get("is_whole"))


class StyleUpdateSchema(BaseSchema):
    name_en = EnglishText(validate=validate.Length(min=2, max=80))
    name_ml = MalayalamText(validate=validate.Length(min=1, max=80))
    description_en = PlainText(allow_none=True, validate=validate.Length(max=300))
    description_ml = PlainText(allow_none=True, validate=validate.Length(max=300))
    default_yield_pct = Percent()
    sort_order = fields.Integer(strict=True, validate=validate.Range(0, 9999))

    @validates_schema
    def _yield(self, data, **_):
        _check_style_yield(data, None)


def _check_style_yield(data: dict, is_whole: bool | None) -> None:
    value = data.get("default_yield_pct")
    if value is None:
        if is_whole is False:
            raise ValidationError("Enter the typical yield (20-100%).", "default_yield_pct")
        return
    if is_whole and value != 100:
        raise ValidationError("Whole fish keeps 100% of its weight.", "default_yield_pct")
    if not Decimal(20) <= value <= Decimal(100):
        raise ValidationError("Must be between 20 and 100.", "default_yield_pct")


class StyleListSchema(BaseSchema):
    include_inactive = fields.Boolean(load_default=False)


# ---------------------------------------------------------------- product options


class OptionSchema(BaseSchema):
    style = fields.String(required=True, validate=CATEGORY_CODE)
    charge_type = fields.String(required=True, validate=validate.OneOf(ChargeType.ALL))
    charge_amount = Money(load_default=Decimal(0), maximum=Decimal(10_000))
    expected_yield_pct = Percent(load_default=None, allow_none=True)  # default: the style's
    is_default = fields.Boolean(load_default=False)
    available_online = fields.Boolean(load_default=True)
    available_walkin = fields.Boolean(load_default=True)

    @validates_schema
    def _rules(self, data, **_):
        if data.get("charge_type") == ChargeType.NONE and data.get("charge_amount"):
            raise ValidationError("No charge: leave the amount at 0.", "charge_amount")
        if not (data.get("available_online", True) or data.get("available_walkin", True)):
            raise ValidationError("Offer it online, at the counter, or both.", "available_online")
        value = data.get("expected_yield_pct")
        if value is not None and not Decimal(20) <= value <= Decimal(100):
            raise ValidationError("Must be between 20 and 100.", "expected_yield_pct")


class OptionsSchema(BaseSchema):
    """PUT replaces the product's options; styles left out are switched off."""

    options = fields.List(
        fields.Nested(OptionSchema), required=True, validate=validate.Length(max=20)
    )

    @validates_schema
    def _set(self, data, **_):
        options = data.get("options") or []
        _unique(options, "style", "options")
        if options and sum(1 for o in options if o["is_default"]) != 1:
            raise ValidationError("Choose exactly one default option.", "options")


class ChargeSchema(BaseSchema):
    """Charge-only edit, allowed with ``prices.update`` (SRS M10 permissions)."""

    charge_type = fields.String(required=True, validate=validate.OneOf(ChargeType.ALL))
    charge_amount = Money(load_default=Decimal(0), maximum=Decimal(10_000))

    @validates_schema
    def _rules(self, data, **_):
        if data.get("charge_type") == ChargeType.NONE and data.get("charge_amount"):
            raise ValidationError("No charge: leave the amount at 0.", "charge_amount")


# ---------------------------------------------------------------- prices


class PriceItemSchema(BaseSchema):
    product = fields.String(required=True, validate=ULID)
    # Rupees per kg (gross or net), per piece or per pack, 2 decimals. Cap checked in the
    # service (PRICE_INVALID).
    unit_price = Money(required=True, maximum=Decimal(100_000))
    reason = Name(load_default=None, allow_none=True, validate=validate.Length(min=3, max=200))
    confirm_large_change = fields.Boolean(load_default=False)


class SetPricesSchema(BaseSchema):
    items = fields.List(
        fields.Nested(PriceItemSchema),
        required=True,
        validate=validate.Length(min=1, max=MAX_PRICE_ITEMS),
    )
    publish = fields.Boolean(load_default=True)  # also confirm for today (CR-26)

    @validates_schema
    def _unique(self, data, **_):
        _unique(data.get("items") or [], "product", "items")


class PublishSchema(BaseSchema):
    products = fields.List(
        fields.String(validate=ULID), load_default=None, validate=validate.Length(max=500)
    )
    all_unchanged = fields.Boolean(load_default=False)  # "Confirm all unchanged" (M09-F2)

    @validates_schema
    def _which(self, data, **_):
        if bool(data.get("products")) == bool(data.get("all_unchanged")):
            raise ValidationError("Send products, or all_unchanged: true.", "products")


class UnpublishSchema(BaseSchema):
    products = fields.List(
        fields.String(validate=ULID), required=True, validate=validate.Length(min=1, max=500)
    )


class HistorySchema(BaseSchema):
    product = fields.String(load_default=None, validate=ULID)
    date_from = fields.Date(load_default=None)
    date_to = fields.Date(load_default=None)
    limit = fields.Integer(load_default=50, validate=validate.Range(min=1, max=200))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0, max=100_000))

    @validates_schema
    def _range(self, data, **_):
        if data.get("date_from") and data.get("date_to") and data["date_from"] > data["date_to"]:
            raise ValidationError("date_from must not be after date_to.", "date_from")


# ---------------------------------------------------------------- estimates


class EstimateLineSchema(BaseSchema):
    product = fields.String(required=True, validate=ULID)
    quantity = fields.Integer(required=True, strict=True, validate=validate.Range(1, MAX_QTY))
    preparation = fields.String(load_default=None, allow_none=True, validate=CATEGORY_CODE)
    # Customer instructions ("medium pieces", "keep the head"): shown to staff, never
    # change the price (M10-F5, BR-M10-6).
    note = PlainText(load_default=None, allow_none=True, validate=validate.Length(max=200))
    # What the customer last saw; a difference must be acknowledged (CR-27, AC-M09-4).
    seen_unit_price = Money(load_default=None, allow_none=True, maximum=Decimal(100_000))
    seen_charge_amount = Money(load_default=None, allow_none=True, maximum=Decimal(10_000))


class EstimateSchema(BaseSchema):
    lines = fields.List(
        fields.Nested(EstimateLineSchema), required=True, validate=validate.Length(min=1, max=50)
    )
    acknowledge_price_change = fields.Boolean(load_default=False)
