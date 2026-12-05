from __future__ import annotations

from marshmallow import fields, validate

from app.core.validation import BaseSchema
from app.modules.auth.schemas import Phone, Trimmed


class CreateEmployeeSchema(BaseSchema):
    full_name = Trimmed(required=True, validate=validate.Length(min=2, max=120))
    phone = Phone(load_default=None)
    preferred_locale = fields.String(load_default="en", validate=validate.OneOf(["en", "ml"]))
    permissions = fields.List(
        fields.String(validate=validate.Length(max=60)),
        required=True,
        validate=validate.Length(min=1, max=50),
    )


class PermissionsSchema(BaseSchema):
    permissions = fields.List(
        fields.String(validate=validate.Length(max=60)),
        required=True,
        validate=validate.Length(min=1, max=50),
    )


class StatusChangeSchema(BaseSchema):
    reason = Trimmed(load_default=None, validate=validate.Length(max=300))
