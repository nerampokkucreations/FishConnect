"""Request schemas for stall customers and credit (SRS M13, M14)."""

from __future__ import annotations

from decimal import Decimal

from marshmallow import ValidationError, fields, validate, validates_schema

from app.core.validation import BaseSchema
from app.modules.auth.schemas import Phone
from app.modules.customers.models import CreditStatus, CustomerStatus, CustomerType, SettlementCycle
from app.modules.purchasing.schemas import UUID, Money
from app.modules.sales.models import PaymentMethod
from app.modules.stalls.schemas import Name, PlainText

PINCODE = validate.Regexp(r"^[1-9]\d{5}$", error="Enter a 6-digit PIN code.")
UTR = validate.Regexp(r"^\d{12}$", error="A UPI reference (UTR) has 12 digits.")
MAX_AMOUNT = Decimal(1_000_000)


class Tag(PlainText):
    pass


def _date_range(data: dict) -> None:
    if data.get("date_from") and data.get("date_to") and data["date_from"] > data["date_to"]:
        raise ValidationError("date_from must not be after date_to.", "date_from")


# ---------------------------------------------------------------- customers


class CustomerCreateSchema(BaseSchema):
    name = Name(required=True, validate=validate.Length(min=2, max=120))
    phone = Phone(load_default=None, allow_none=True)
    customer_type = fields.String(
        load_default=CustomerType.HOUSEHOLD, validate=validate.OneOf(CustomerType.ALL)
    )
    address_line = PlainText(load_default=None, allow_none=True, validate=validate.Length(max=200))
    landmark = PlainText(load_default=None, allow_none=True, validate=validate.Length(max=120))
    locality = PlainText(load_default=None, allow_none=True, validate=validate.Length(max=120))
    pincode = fields.String(load_default=None, allow_none=True, validate=PINCODE)
    notes = PlainText(load_default=None, allow_none=True, validate=validate.Length(max=500))
    tags = fields.List(
        Tag(validate=validate.Length(min=1, max=30)),
        load_default=None,
        allow_none=True,
        validate=validate.Length(max=10),
    )


class CustomerUpdateSchema(BaseSchema):
    name = Name(validate=validate.Length(min=2, max=120))
    phone = Phone(allow_none=True)
    customer_type = fields.String(validate=validate.OneOf(CustomerType.ALL))
    address_line = PlainText(allow_none=True, validate=validate.Length(max=200))
    landmark = PlainText(allow_none=True, validate=validate.Length(max=120))
    locality = PlainText(allow_none=True, validate=validate.Length(max=120))
    pincode = fields.String(allow_none=True, validate=PINCODE)
    notes = PlainText(allow_none=True, validate=validate.Length(max=500))
    tags = fields.List(
        Tag(validate=validate.Length(min=1, max=30)),
        allow_none=True,
        validate=validate.Length(max=10),
    )

    @validates_schema
    def _not_empty(self, data, **_):
        if not data:
            raise ValidationError("Send at least one field to change.", "_schema")


class CustomerListSchema(BaseSchema):
    q = PlainText(load_default=None, validate=validate.Length(min=1, max=60))
    status = fields.String(load_default=None, validate=validate.OneOf(CustomerStatus.ALL))
    customer_type = fields.String(load_default=None, validate=validate.OneOf(CustomerType.ALL))
    has_credit = fields.Boolean(load_default=None)
    limit = fields.Integer(load_default=50, validate=validate.Range(min=1, max=200))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0, max=100_000))


class BlockSchema(BaseSchema):
    reason = Name(required=True, validate=validate.Length(min=3, max=200))


class StatusReasonSchema(BaseSchema):
    reason = Name(load_default=None, allow_none=True, validate=validate.Length(min=3, max=200))


class HistorySchema(BaseSchema):
    date_from = fields.Date(load_default=None)
    date_to = fields.Date(load_default=None)
    include_voided = fields.Boolean(load_default=False)
    limit = fields.Integer(load_default=50, validate=validate.Range(min=1, max=200))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0, max=100_000))

    @validates_schema
    def _range(self, data, **_):
        _date_range(data)


# ---------------------------------------------------------------- credit


class CreditSetupSchema(BaseSchema):
    credit_limit = Money(required=True, maximum=MAX_AMOUNT)
    settlement_cycle = fields.String(
        load_default=SettlementCycle.MONTHLY, validate=validate.OneOf(SettlementCycle.ALL)
    )
    grace_days = fields.Integer(load_default=None, strict=True, validate=validate.Range(0, 60))


class CreditUpdateSchema(BaseSchema):
    credit_limit = Money(maximum=MAX_AMOUNT)
    settlement_cycle = fields.String(validate=validate.OneOf(SettlementCycle.ALL))
    grace_days = fields.Integer(strict=True, validate=validate.Range(0, 60))
    status = fields.String(validate=validate.OneOf(CreditStatus.ALL))
    reason = Name(load_default=None, allow_none=True, validate=validate.Length(min=3, max=200))

    @validates_schema
    def _not_empty(self, data, **_):
        if not {k for k in data if k != "reason"}:
            raise ValidationError("Send at least one field to change.", "_schema")


class RepaymentSchema(BaseSchema):
    client_txn_id = fields.String(required=True, validate=UUID)
    amount = Money(required=True, maximum=MAX_AMOUNT)
    method = fields.String(required=True, validate=validate.OneOf(PaymentMethod.ALL))
    upi_utr = fields.String(load_default=None, allow_none=True, validate=UTR)
    reference = PlainText(load_default=None, allow_none=True, validate=validate.Length(max=60))
    payment_date = fields.Date(load_default=None)  # default: today
    note = PlainText(load_default=None, allow_none=True, validate=validate.Length(max=300))

    @validates_schema
    def _rules(self, data, **_):
        if data.get("amount") is not None and data["amount"] <= 0:
            raise ValidationError("Must be more than 0.", "amount")
        if data.get("upi_utr") and data.get("method") != PaymentMethod.UPI:
            raise ValidationError("A UTR is only for UPI payments.", "upi_utr")


class WriteOffSchema(BaseSchema):
    client_txn_id = fields.String(required=True, validate=UUID)
    amount = Money(required=True, maximum=MAX_AMOUNT)
    reason = Name(required=True, validate=validate.Length(min=3, max=200))

    @validates_schema
    def _positive(self, data, **_):
        if data.get("amount") is not None and data["amount"] <= 0:
            raise ValidationError("Must be more than 0.", "amount")


class LedgerSchema(BaseSchema):
    date_from = fields.Date(load_default=None)
    date_to = fields.Date(load_default=None)
    limit = fields.Integer(load_default=100, validate=validate.Range(min=1, max=500))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0, max=100_000))

    @validates_schema
    def _range(self, data, **_):
        _date_range(data)


class StatementSchema(BaseSchema):
    date_from = fields.Date(load_default=None)  # default: 30 days before date_to
    date_to = fields.Date(load_default=None)  # default: today

    @validates_schema
    def _range(self, data, **_):
        _date_range(data)


class ReceivablesSchema(BaseSchema):
    status = fields.String(load_default=None, validate=validate.OneOf(CreditStatus.ALL))
    overdue = fields.Boolean(load_default=None)
    limit = fields.Integer(load_default=100, validate=validate.Range(min=1, max=500))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0, max=100_000))
