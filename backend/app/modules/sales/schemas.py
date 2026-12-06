"""Request schemas for walk-in sales (SRS M11).

Quantities are integers in the product's stock unit: grams for weighed products (gross
weight on the scale), pieces or packs for counted ones. Money is rupees with at most 2
decimals. Every sale carries a client-generated ``client_txn_id`` (BR-M11-8).
"""

from __future__ import annotations

from decimal import Decimal

from marshmallow import ValidationError, fields, validate, validates_schema

from app.core.validation import BaseSchema
from app.modules.catalog.schemas import CATEGORY_CODE, ULID
from app.modules.purchasing.schemas import MAX_QTY, UUID, Money
from app.modules.sales.models import PaymentMethod, SaleStatus
from app.modules.stalls.schemas import Name, PlainText

UTR = validate.Regexp(r"^\d{12}$", error="A UPI reference (UTR) has 12 digits.")
SALE_METHODS = (*PaymentMethod.ALL, PaymentMethod.CREDIT)
MAX_AMOUNT = Decimal(1_000_000)


class SaleLineSchema(BaseSchema):
    product = fields.String(required=True, validate=ULID)
    quantity = fields.Integer(required=True, strict=True, validate=validate.Range(1, MAX_QTY))
    net_weight_g = fields.Integer(
        load_default=None, allow_none=True, strict=True, validate=validate.Range(1, MAX_QTY)
    )
    pieces = fields.Integer(
        load_default=None, allow_none=True, strict=True, validate=validate.Range(1, 1000)
    )
    preparation = fields.String(load_default=None, allow_none=True, validate=CATEGORY_CODE)
    # Bargaining (BR-M11-4): a price below today's price, with a reason.
    unit_price = Money(load_default=None, allow_none=True, maximum=Decimal(100_000))
    override_reason = Name(
        load_default=None, allow_none=True, validate=validate.Length(min=3, max=200)
    )
    note = PlainText(load_default=None, allow_none=True, validate=validate.Length(max=200))

    @validates_schema
    def _rules(self, data, **_):
        if data.get("unit_price") is not None and data["unit_price"] <= 0:
            raise ValidationError("Must be more than 0.", "unit_price")


class SalePaymentSchema(BaseSchema):
    method = fields.String(required=True, validate=validate.OneOf(SALE_METHODS))
    amount = Money(required=True, maximum=MAX_AMOUNT)
    tendered = Money(load_default=None, allow_none=True, maximum=MAX_AMOUNT)  # cash given
    upi_utr = fields.String(load_default=None, allow_none=True, validate=UTR)
    reference = PlainText(load_default=None, allow_none=True, validate=validate.Length(max=60))

    @validates_schema
    def _rules(self, data, **_):
        if data.get("amount") is not None and data["amount"] <= 0:
            raise ValidationError("Must be more than 0.", "amount")
        if data.get("tendered") is not None:
            if data.get("method") != PaymentMethod.CASH:
                raise ValidationError("Only cash has an amount tendered.", "tendered")
            if data.get("amount") is not None and data["tendered"] < data["amount"]:
                raise ValidationError("Less than the cash amount.", "tendered")
        if data.get("upi_utr") and data.get("method") != PaymentMethod.UPI:
            raise ValidationError("A UTR is only for UPI payments.", "upi_utr")


class SaleCreateSchema(BaseSchema):
    client_txn_id = fields.String(required=True, validate=UUID)
    customer = fields.String(load_default=None, allow_none=True, validate=ULID)
    lines = fields.List(
        fields.Nested(SaleLineSchema), required=True, validate=validate.Length(min=1, max=50)
    )
    payments = fields.List(
        fields.Nested(SalePaymentSchema), required=True, validate=validate.Length(min=1, max=4)
    )
    discount_amount = Money(load_default=Decimal("0.00"), maximum=MAX_AMOUNT)
    discount_reason = Name(
        load_default=None, allow_none=True, validate=validate.Length(min=3, max=200)
    )
    credit_override_reason = Name(
        load_default=None, allow_none=True, validate=validate.Length(min=3, max=200)
    )
    add_missing_stock = fields.Boolean(load_default=False)  # design D2
    note = PlainText(load_default=None, allow_none=True, validate=validate.Length(max=300))

    @validates_schema
    def _rules(self, data, **_):
        methods = [p["method"] for p in data.get("payments") or []]
        if len(methods) != len(set(methods)):
            raise ValidationError("Use each payment method once.", "payments")
        if PaymentMethod.CREDIT in methods and not data.get("customer"):
            raise ValidationError("Choose the customer for a credit sale.", "customer")
        if data.get("discount_amount") and not data.get("discount_reason"):
            raise ValidationError("Give a reason for the discount.", "discount_reason")


class VoidSchema(BaseSchema):
    reason = Name(required=True, validate=validate.Length(min=3, max=200))


class SaleListSchema(BaseSchema):
    date_from = fields.Date(load_default=None)  # default: today
    date_to = fields.Date(load_default=None)
    status = fields.String(load_default=None, validate=validate.OneOf(SaleStatus.ALL))
    customer = fields.String(load_default=None, validate=ULID)
    receipt_number = PlainText(load_default=None, validate=validate.Length(min=1, max=30))
    limit = fields.Integer(load_default=50, validate=validate.Range(min=1, max=200))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0, max=100_000))

    @validates_schema
    def _range(self, data, **_):
        if data.get("date_from") and data.get("date_to") and data["date_from"] > data["date_to"]:
            raise ValidationError("date_from must not be after date_to.", "date_from")


class DailySchema(BaseSchema):
    date = fields.Date(load_default=None)  # default: today


class SalesSettingsSchema(BaseSchema):
    allow_unrecorded_stock_add = fields.Boolean(required=True)
