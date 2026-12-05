"""Request schemas for /auth. Unknown fields are rejected (BaseSchema), so a client can't
send platform_role, status, tenant_id or similar privileged fields."""

from __future__ import annotations

import re

from marshmallow import ValidationError, fields, validate, validates

from app.core.validation import BaseSchema

_PHONE_DIGITS = re.compile(r"^[6-9]\d{9}$")
_SEPARATORS = re.compile(r"[\s\-().]")


def normalize_phone(raw: str) -> str | None:
    """Indian mobile → E.164 (+91XXXXXXXXXX), or None if invalid (SRS M01 validation)."""
    digits = _SEPARATORS.sub("", raw or "")
    if digits.startswith("+91"):
        digits = digits[3:]
    elif digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    return f"+91{digits}" if _PHONE_DIGITS.match(digits) else None


class Trimmed(fields.String):
    def _deserialize(self, value, attr, data, **kwargs):
        result = super()._deserialize(value, attr, data, **kwargs)
        return " ".join(result.split())


class Phone(fields.String):
    def _deserialize(self, value, attr, data, **kwargs):
        normalized = normalize_phone(super()._deserialize(value, attr, data, **kwargs))
        if normalized is None:
            raise ValidationError("Enter a valid Indian mobile number.")
        return normalized


class LowerEmail(fields.Email):
    def _deserialize(self, value, attr, data, **kwargs):
        if isinstance(value, str):
            value = value.strip().lower()
        return super()._deserialize(value, attr, data, **kwargs)


def _name_field():
    return Trimmed(required=True, validate=validate.Length(min=2, max=120))


def _password_field():
    # Length is checked here; the full policy (common passwords, personal data) in services.
    return fields.String(required=True, validate=validate.Length(min=1, max=128))


class _TermsMixin(BaseSchema):
    accept_terms = fields.Boolean(required=True)

    @validates("accept_terms")
    def _must_accept(self, value, **_):
        if value is not True:
            raise ValidationError("You must accept the terms and privacy notice.")


class RegisterCustomerSchema(_TermsMixin):
    full_name = _name_field()
    phone = Phone(required=True)
    email = LowerEmail(load_default=None, validate=validate.Length(max=254))
    password = _password_field()
    preferred_locale = fields.String(load_default="en", validate=validate.OneOf(["en", "ml"]))


class RegisterOwnerSchema(_TermsMixin):
    full_name = _name_field()
    phone = Phone(required=True)
    email = LowerEmail(required=True, validate=validate.Length(max=254))
    password = _password_field()
    preferred_locale = fields.String(load_default="en", validate=validate.OneOf(["en", "ml"]))
    stall_name = Trimmed(required=True, validate=validate.Length(min=2, max=150))


class BecomeOwnerSchema(_TermsMixin):
    stall_name = Trimmed(required=True, validate=validate.Length(min=2, max=150))
    email = LowerEmail(load_default=None, validate=validate.Length(max=254))


class LoginSchema(BaseSchema):
    identifier = fields.String(required=True, validate=validate.Length(min=1, max=254))
    password = fields.String(required=True, validate=validate.Length(min=1, max=128))
    totp_code = fields.String(load_default=None, validate=validate.Regexp(r"^\d{6}$"))


class ForgotPasswordSchema(BaseSchema):
    email = LowerEmail(required=True, validate=validate.Length(max=254))


class ResetPasswordSchema(BaseSchema):
    token = fields.String(required=True, validate=validate.Length(min=20, max=200))
    new_password = _password_field()


class ChangePasswordSchema(BaseSchema):
    current_password = fields.String(required=True, validate=validate.Length(min=1, max=128))
    new_password = _password_field()


class TokenSchema(BaseSchema):
    token = fields.String(required=True, validate=validate.Length(min=20, max=200))
