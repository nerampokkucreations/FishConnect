"""Walk-in sale error codes (SRS M11 error scenarios)."""

from __future__ import annotations

from app.core.errors import APIError, BusinessRuleViolation, Conflict, NotFound


class SaleNotFound(NotFound):
    code = "SALE_NOT_FOUND"
    message = "Sale not found."


class PaymentMismatch(BusinessRuleViolation):
    code = "PAYMENT_MISMATCH"
    message = "The payments don't add up to the sale total."


class OverrideNotPermitted(APIError):
    status_code = 403
    code = "OVERRIDE_NOT_PERMITTED"
    message = "You don't have permission to change prices or give this discount."


class ProductNotSoldWalkin(BusinessRuleViolation):
    code = "PRODUCT_NOT_AVAILABLE"
    message = "This product isn't sold at the counter."


class SaleAlreadyVoided(Conflict):
    code = "SALE_ALREADY_VOIDED"
    message = "This sale was already voided."


class VoidWindowClosed(BusinessRuleViolation):
    code = "VOID_WINDOW_CLOSED"
    message = "Sales can be voided only on the day they were made. Record a refund instead."


class UnrecordedStockNotPermitted(APIError):
    status_code = 403
    code = "UNRECORDED_STOCK_NOT_PERMITTED"
    message = "You can't add missing stock. Ask someone with stock adjustment permission."
