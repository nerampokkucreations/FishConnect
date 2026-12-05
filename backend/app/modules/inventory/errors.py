"""Stock and inventory error codes (SRS M08 error scenarios)."""

from __future__ import annotations

from app.core.errors import APIError, BusinessRuleViolation, Conflict, NotFound


class InsufficientStock(BusinessRuleViolation):
    code = "INSUFFICIENT_STOCK"
    message = "Not enough stock. Stock can never go below zero."


class StockConflict(Conflict):
    code = "STOCK_CONFLICT"
    message = "Stock changed while saving. Nothing was saved; please try again."


class IdempotencyKeyReused(APIError):
    status_code = 422
    code = "IDEMPOTENCY_KEY_REUSED"
    message = "This client_txn_id was already used for a different request."


class ReservationNotFound(NotFound):
    code = "RESERVATION_NOT_FOUND"
    message = "Reservation not found."


class ReservationClosed(Conflict):
    code = "RESERVATION_CLOSED"
    message = "This reservation was already finalized or released."


class AdjustmentNotFound(NotFound):
    code = "ADJUSTMENT_NOT_FOUND"
    message = "Stock adjustment not found."


class WastageNotFound(NotFound):
    code = "WASTAGE_NOT_FOUND"
    message = "Wastage entry not found."


class BatchNotFound(NotFound):
    code = "BATCH_NOT_FOUND"
    message = "Stock batch not found."
