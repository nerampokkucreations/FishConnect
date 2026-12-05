"""Supplier and purchase error codes (SRS M06/M07 error scenarios)."""

from __future__ import annotations

from app.core.errors import APIError, BusinessRuleViolation, Conflict, NotFound


class SupplierNotFound(NotFound):
    code = "SUPPLIER_NOT_FOUND"
    message = "Supplier not found."


class SupplierDuplicate(Conflict):
    code = "SUPPLIER_DUPLICATE"
    message = "A supplier with this phone number already exists."


class SupplierInactive(BusinessRuleViolation):
    code = "SUPPLIER_INACTIVE"
    message = "This supplier is deactivated. Reactivate them to record new purchases."


class PurchaseNotFound(NotFound):
    code = "PURCHASE_NOT_FOUND"
    message = "Purchase not found."


class PurchaseNotEditable(Conflict):
    code = "PURCHASE_NOT_EDITABLE"
    message = "Only draft purchases can be changed."


class PurchaseLocked(Conflict):
    code = "PURCHASE_LOCKED"
    message = "Stock from this purchase has already been used. Correct it with a stock adjustment."


class DateOutOfRange(APIError):
    status_code = 400
    code = "DATE_OUT_OF_RANGE"
    message = "The purchase date must be today or within the last 30 days."


class ArrivalTimeInvalid(APIError):
    status_code = 400
    code = "ARRIVAL_TIME_INVALID"
    message = "The arrival time can't be in the future and must fall on the purchase date."


class AmountMismatch(APIError):
    status_code = 400
    code = "AMOUNT_MISMATCH"
    message = "Line amount must equal quantity times rate (within ₹1)."


class StockConflict(Conflict):
    code = "STOCK_CONFLICT"
    message = "Stock changed while saving. Nothing was saved; please try again."
