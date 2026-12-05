"""Request schemas for stall onboarding and profile management."""

from __future__ import annotations

import re
from decimal import Decimal

from marshmallow import ValidationError, fields, validate, validates_schema

from app.core.validation import BaseSchema
from app.modules.auth.schemas import Phone, Trimmed

_TAGS = re.compile(r"<[^>]*>")
GSTIN_RE = r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$"


class PlainText(fields.String):
    """Multi-line text with HTML tags removed (SRS M02: HTML stripped)."""

    def _deserialize(self, value, attr, data, **kwargs):
        text = _TAGS.sub("", super()._deserialize(value, attr, data, **kwargs))
        lines = [" ".join(line.split()) for line in text.strip().splitlines()]
        return "\n".join(lines) or None


class Name(Trimmed):
    def _deserialize(self, value, attr, data, **kwargs):
        return _TAGS.sub("", super()._deserialize(value, attr, data, **kwargs)).strip()


class StallProfileSchema(BaseSchema):
    """Create (all required fields) or PATCH (partial) the stall profile."""

    legal_name = Name(required=True, validate=validate.Length(min=2, max=150))
    display_name_en = Name(required=True, validate=validate.Length(min=2, max=80))
    display_name_ml = Name(
        load_default=None, allow_none=True, validate=validate.Length(min=2, max=80)
    )
    description_en = PlainText(
        load_default=None, allow_none=True, validate=validate.Length(max=1000)
    )
    description_ml = PlainText(
        load_default=None, allow_none=True, validate=validate.Length(max=1000)
    )
    contact_phone = Phone(required=True)
    whatsapp_phone = Phone(load_default=None, allow_none=True)
    address_line1 = Name(required=True, validate=validate.Length(min=3, max=200))
    address_line2 = Name(load_default=None, allow_none=True, validate=validate.Length(max=200))
    landmark = Name(load_default=None, allow_none=True, validate=validate.Length(max=120))
    locality = Name(required=True, validate=validate.Length(min=2, max=120))
    district_code = fields.String(required=True, validate=validate.Regexp(r"^[A-Z]{2,10}$"))
    pincode = fields.String(required=True, validate=validate.Regexp(r"^[1-9]\d{5}$"))
    latitude = fields.Float(required=True, validate=validate.Range(min=-90, max=90))
    longitude = fields.Float(required=True, validate=validate.Range(min=-180, max=180))
    fssai_number = fields.String(
        load_default=None, allow_none=True, validate=validate.Regexp(r"^\d{14}$")
    )
    gstin = fields.String(load_default=None, allow_none=True, validate=validate.Regexp(GSTIN_RE))

    @validates_schema
    def _location_pair(self, data, partial=None, **_):
        if partial and (("latitude" in data) != ("longitude" in data)):
            raise ValidationError("Send latitude and longitude together.", "latitude")


class HoursSessionSchema(BaseSchema):
    day_of_week = fields.Integer(required=True, strict=True, validate=validate.Range(1, 7))
    opens_at = fields.Time(required=True, format="%H:%M")
    closes_at = fields.Time(required=True, format="%H:%M")

    @validates_schema
    def _order(self, data, **_):
        if data["closes_at"] <= data["opens_at"]:
            raise ValidationError(
                "Closing time must be after opening time (overnight sessions aren't supported).",
                "closes_at",
            )


class HoursSchema(BaseSchema):
    sessions = fields.List(
        fields.Nested(HoursSessionSchema), required=True, validate=validate.Length(min=1, max=28)
    )


_MONEY = {"places": 2, "as_string": True, "validate": validate.Range(min=0, max=100_000)}


class FeeBandSchema(BaseSchema):
    from_m = fields.Integer(required=True, strict=True, validate=validate.Range(min=0))
    to_m = fields.Integer(required=True, strict=True, validate=validate.Range(min=1))
    fee = fields.Decimal(required=True, **_MONEY)


class FulfilmentSchema(BaseSchema):
    pickup_enabled = fields.Boolean(required=True)
    delivery_enabled = fields.Boolean(required=True)
    delivery_radius_m = fields.Integer(required=True, strict=True, validate=validate.Range(min=500))
    min_order_pickup = fields.Decimal(load_default=Decimal("0.00"), **_MONEY)
    min_order_delivery = fields.Decimal(load_default=Decimal("0.00"), **_MONEY)
    free_delivery_threshold = fields.Decimal(load_default=None, allow_none=True, **_MONEY)
    fee_bands = fields.List(
        fields.Nested(FeeBandSchema), load_default=list, validate=validate.Length(max=10)
    )


class StallStatusSchema(BaseSchema):
    status = fields.String(required=True, validate=validate.OneOf(["ACTIVE", "INACTIVE"]))


class PhotoKindSchema(BaseSchema):
    kind = fields.String(load_default="gallery", validate=validate.OneOf(["cover", "gallery"]))
