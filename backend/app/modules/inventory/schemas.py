"""Request schemas for stock views, adjustments and wastage (SRS M08 validation).

Quantities are integers in the product's stock unit: grams for weighed products, whole
pieces for PIECE_FIXED / PACK (``"quantity": 1500`` is 1.500 kg). Strings, decimals and
values <= 0 are rejected. Costs, values and stock figures are computed by the server.
"""

from __future__ import annotations

from decimal import Decimal

from marshmallow import ValidationError, fields, validate, validates_schema

from app.core.validation import BaseSchema
from app.modules.catalog.schemas import ULID
from app.modules.inventory.models import AdjustmentReason, LossReason, LossType, MovementType
from app.modules.purchasing.schemas import MAX_QTY, UUID, Money
from app.modules.stalls.schemas import PlainText

STOCK_STATUSES = ("IN_STOCK", "LOW_STOCK", "OUT_OF_STOCK", "OVER_RESERVED")


def Quantity(**kwargs):
    return fields.Integer(strict=True, validate=validate.Range(1, MAX_QTY), **kwargs)


class _Page(BaseSchema):
    limit = fields.Integer(load_default=50, validate=validate.Range(min=1, max=200))
    offset = fields.Integer(load_default=0, validate=validate.Range(min=0, max=100_000))


class _DateRange(_Page):
    date_from = fields.Date(load_default=None)
    date_to = fields.Date(load_default=None)

    @validates_schema
    def _range(self, data, **_):
        if data.get("date_from") and data.get("date_to") and data["date_from"] > data["date_to"]:
            raise ValidationError("date_from must not be after date_to.", "date_from")


def _note_for_other(data: dict) -> None:
    if data.get("reason_code") == "OTHER" and not data.get("note"):
        raise ValidationError("Explain the reason in a note.", "note")


# ---------------------------------------------------------------- views


class StockListSchema(_Page):
    in_stock = fields.Boolean(load_default=None, allow_none=True)
    status = fields.String(load_default=None, validate=validate.OneOf(STOCK_STATUSES))
    limit = fields.Integer(load_default=100, validate=validate.Range(min=1, max=200))


class MovementListSchema(_DateRange):
    product = fields.String(load_default=None, validate=ULID)
    batch = fields.String(load_default=None, validate=ULID)
    movement_type = fields.String(load_default=None, validate=validate.OneOf(MovementType.ALL))


class BatchListSchema(_Page):
    product = fields.String(load_default=None, validate=ULID)
    status = fields.String(
        load_default="open", validate=validate.OneOf(["open", "depleted", "void", "all"])
    )


class DailySummarySchema(BaseSchema):
    date = fields.Date(load_default=None)  # default: today (IST)
    product = fields.String(load_default=None, validate=ULID)


class ReservationListSchema(_Page):
    product = fields.String(load_default=None, validate=ULID)
    status = fields.String(
        load_default="ACTIVE", validate=validate.OneOf(["ACTIVE", "CONSUMED", "RELEASED", "ALL"])
    )


class StockSettingsSchema(BaseSchema):
    online_buffer_qty = fields.Integer(strict=True, validate=validate.Range(0, MAX_QTY))
    is_sold_out_online = fields.Boolean()

    @validates_schema
    def _something(self, data, **_):
        if not data:
            raise ValidationError("Send online_buffer_qty or is_sold_out_online.", "_schema")


# ---------------------------------------------------------------- adjustments


class AdjustmentSchema(BaseSchema):
    client_txn_id = fields.String(required=True, validate=UUID)  # idempotency key
    product = fields.String(required=True, validate=ULID)
    direction = fields.String(required=True, validate=validate.OneOf(["IN", "OUT"]))
    quantity = Quantity(required=True)
    reason_code = fields.String(required=True, validate=validate.OneOf(AdjustmentReason.IN))
    note = PlainText(load_default=None, allow_none=True, validate=validate.Length(max=300))
    # Cost of stock added (per kg or per piece); unknown if omitted. IN only.
    unit_cost = Money(load_default=None, allow_none=True, maximum=Decimal(100_000))

    @validates_schema
    def _rules(self, data, **_):
        if data.get("direction") == "OUT":
            if data.get("reason_code") not in AdjustmentReason.OUT:
                raise ValidationError(
                    f"For stock out use one of {', '.join(AdjustmentReason.OUT)}. "
                    "Record spoiled or damaged fish as wastage.",
                    "reason_code",
                )
            if data.get("unit_cost") is not None:
                raise ValidationError("Only stock added has a cost.", "unit_cost")
        _note_for_other(data)


class AdjustmentListSchema(_DateRange):
    product = fields.String(load_default=None, validate=ULID)
    direction = fields.String(load_default=None, validate=validate.OneOf(["IN", "OUT"]))
    reason_code = fields.String(load_default=None, validate=validate.OneOf(AdjustmentReason.ALL))


# ---------------------------------------------------------------- wastage and damage


class LossSchema(BaseSchema):
    client_txn_id = fields.String(required=True, validate=UUID)
    product = fields.String(required=True, validate=ULID)
    loss_type = fields.String(load_default=LossType.WASTAGE, validate=validate.OneOf(LossType.ALL))
    quantity = Quantity(required=True)
    reason_code = fields.String(required=True)
    note = PlainText(load_default=None, allow_none=True, validate=validate.Length(max=300))

    @validates_schema
    def _rules(self, data, **_):
        allowed = getattr(LossReason, data.get("loss_type") or "", None)
        if allowed and data.get("reason_code") not in allowed:
            raise ValidationError(f"Must be one of: {', '.join(allowed)}.", "reason_code")
        _note_for_other(data)


class LossListSchema(_DateRange):
    product = fields.String(load_default=None, validate=ULID)
    loss_type = fields.String(load_default=None, validate=validate.OneOf(LossType.ALL))
    reason_code = fields.String(load_default=None, validate=validate.OneOf(LossReason.ALL))
