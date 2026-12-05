"""Request schemas for suppliers and purchases (SRS M07 required fields and validation).

Totals, allocated charges and landed costs are always computed on the server; the client
can't send them (unknown fields are rejected).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from marshmallow import ValidationError, fields, validate, validates_schema

from app.core.validation import BaseSchema
from app.modules.auth.schemas import Phone
from app.modules.catalog.schemas import ULID
from app.modules.purchasing.models import ChargeType, SourceType, SupplierType
from app.modules.stalls.schemas import Name, PlainText
from app.modules.stalls.serializers import IST

UUID = validate.Regexp(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
    error="Send a UUID.",
)
MAX_LINES = 50
MAX_QTY = 2_000_000  # 2,000 kg in grams (or pieces) per line - SRS M06 sanity cap


class Money(fields.Field):
    """Rupees with at most 2 decimal places, as a JSON number or string. Extra precision is
    rejected, not rounded."""

    def __init__(self, *, maximum: Decimal, **kwargs):
        super().__init__(**kwargs)
        self.maximum = maximum

    def _deserialize(self, value, attr, data, **kwargs):
        if isinstance(value, bool):
            raise ValidationError("Enter an amount.")
        try:
            number = Decimal(str(value).strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValidationError("Enter an amount.") from exc
        if not number.is_finite() or number < 0:
            raise ValidationError("Must be 0 or more.")
        if number.as_tuple().exponent < -2:
            raise ValidationError("Use at most 2 decimal places.")
        if number > self.maximum:
            raise ValidationError(f"Must be at most {self.maximum}.")
        return number


# ---------------------------------------------------------------- suppliers


class SupplierSchema(BaseSchema):
    name = Name(required=True, validate=validate.Length(min=2, max=120))
    supplier_type = fields.String(load_default="OTHER", validate=validate.OneOf(SupplierType.ALL))
    phone = Phone(load_default=None, allow_none=True)
    location_text = Name(load_default=None, allow_none=True, validate=validate.Length(max=200))
    notes = PlainText(load_default=None, allow_none=True, validate=validate.Length(max=500))


class SupplierListSchema(BaseSchema):
    q = fields.String(load_default=None, validate=validate.Length(min=1, max=60))
    supplier_type = fields.String(load_default=None, validate=validate.OneOf(SupplierType.ALL))
    status = fields.String(
        load_default="active", validate=validate.OneOf(["active", "inactive", "all"])
    )
    limit = fields.Integer(load_default=50, validate=validate.Range(min=1, max=100))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0, max=10_000))


class HistorySchema(BaseSchema):
    limit = fields.Integer(load_default=20, validate=validate.Range(min=1, max=100))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0, max=10_000))


# ---------------------------------------------------------------- purchases


class PurchaseLineSchema(BaseSchema):
    product = fields.String(required=True, validate=ULID)
    # Grams for weighed products (KG, PIECE_WEIGHED); whole pieces for PIECE_FIXED / PACK.
    quantity = fields.Integer(required=True, strict=True, validate=validate.Range(1, MAX_QTY))
    rate = Money(load_default=None, allow_none=True, maximum=Decimal(100_000))  # per kg / piece
    amount = Money(load_default=None, allow_none=True, maximum=Decimal(10_000_000))
    quality_note = Name(load_default=None, allow_none=True, validate=validate.Length(max=200))

    @validates_schema
    def _price(self, data, **_):
        if data.get("rate") is None and data.get("amount") is None:
            raise ValidationError("Enter the rate, the amount, or both.", "rate")


class ChargeSchema(BaseSchema):
    charge_type = fields.String(required=True, validate=validate.OneOf(ChargeType.ALL))
    amount = Money(required=True, maximum=Decimal(1_000_000))
    description = Name(load_default=None, allow_none=True, validate=validate.Length(max=120))

    @validates_schema
    def _describe_other(self, data, **_):
        if data.get("charge_type") == "OTHER" and not data.get("description"):
            raise ValidationError("Describe the expense.", "description")


class PurchaseBodySchema(BaseSchema):
    """Fields of a purchase. PUT on a draft replaces all of them."""

    supplier = fields.String(load_default=None, allow_none=True, validate=ULID)
    supplier_name = Name(load_default=None, allow_none=True, validate=validate.Length(2, 120))
    source_type = fields.String(required=True, validate=validate.OneOf(SourceType.ALL))
    purchase_date = fields.Date(load_default=None, allow_none=True)  # default: today (IST)
    arrived_at = fields.AwareDateTime(load_default=None, allow_none=True, default_timezone=IST)
    supplier_bill_no = Name(load_default=None, allow_none=True, validate=validate.Length(max=40))
    note = PlainText(load_default=None, allow_none=True, validate=validate.Length(max=500))
    allocation_basis = fields.String(
        load_default=None, allow_none=True, validate=validate.OneOf(["WEIGHT", "VALUE"])
    )
    items = fields.List(
        fields.Nested(PurchaseLineSchema),
        required=True,
        validate=validate.Length(min=1, max=MAX_LINES),
    )
    charges = fields.List(
        fields.Nested(ChargeSchema), load_default=list, validate=validate.Length(max=20)
    )

    @validates_schema
    def _supplier(self, data, **_):
        if data.get("supplier") and data.get("supplier_name"):
            raise ValidationError("Choose a supplier or type a name, not both.", "supplier")
        if not data.get("supplier") and not data.get("supplier_name"):
            raise ValidationError("Choose a supplier or type the supplier's name.", "supplier")


class PurchaseCreateSchema(PurchaseBodySchema):
    client_txn_id = fields.String(required=True, validate=UUID)  # idempotency key
    complete = fields.Boolean(load_default=False)  # create and complete in one transaction


class PurchaseListSchema(BaseSchema):
    status = fields.String(
        load_default=None, validate=validate.OneOf(["DRAFT", "COMPLETED", "VOID", "CANCELLED"])
    )
    supplier = fields.String(load_default=None, validate=ULID)
    product = fields.String(load_default=None, validate=ULID)
    date_from = fields.Date(load_default=None)
    date_to = fields.Date(load_default=None)
    limit = fields.Integer(load_default=20, validate=validate.Range(min=1, max=100))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0, max=10_000))

    @validates_schema
    def _range(self, data, **_):
        if data.get("date_from") and data.get("date_to") and data["date_from"] > data["date_to"]:
            raise ValidationError("date_from must not be after date_to.", "date_from")


class VoidSchema(BaseSchema):
    reason = Name(required=True, validate=validate.Length(min=3, max=200))


class StockListSchema(BaseSchema):
    in_stock = fields.Boolean(load_default=None, allow_none=True)
    limit = fields.Integer(load_default=100, validate=validate.Range(min=1, max=200))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0, max=10_000))
