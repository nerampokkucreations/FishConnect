"""Pricing and preparation error codes (SRS M09 / M10 error scenarios)."""

from __future__ import annotations

from app.core.errors import APIError, BusinessRuleViolation, Conflict, NotFound


class PriceInvalid(APIError):
    status_code = 400
    code = "PRICE_INVALID"
    message = "The price must be more than ₹0 and within the allowed maximum."


class PriceChangeConfirmRequired(Conflict):
    code = "PRICE_CHANGE_CONFIRM_REQUIRED"
    message = (
        "This price changes by more than 50%. Check it, then send it again with "
        "confirm_large_change and a reason."
    )


class NoPrice(BusinessRuleViolation):
    code = "NO_PRICE"
    message = "Set a price for this product first."


class PriceChangedDuringCheckout(Conflict):
    code = "PRICE_CHANGED_DURING_CHECKOUT"
    message = "Prices changed since you added these items. Review and accept the new prices."


class ProductNotAvailable(BusinessRuleViolation):
    code = "PRODUCT_NOT_AVAILABLE"
    message = "This product isn't available online today."


class QuantityInvalid(APIError):
    status_code = 400
    code = "QUANTITY_INVALID"
    message = "The quantity doesn't match the product's minimum, step or maximum."


class StyleNotFound(NotFound):
    code = "PREPARATION_STYLE_NOT_FOUND"
    message = "Preparation style not found."


class StyleExists(Conflict):
    code = "PREPARATION_STYLE_EXISTS"
    message = "A preparation style with this code already exists."


class PreparationUnavailable(BusinessRuleViolation):
    code = "PREPARATION_UNAVAILABLE"
    message = "This preparation isn't available for this product."


class PreparationInvalid(APIError):
    status_code = 400
    code = "PREPARATION_INVALID"
    message = "The preparation options are not valid."


class NetExceedsGross(APIError):
    status_code = 400
    code = "NET_EXCEEDS_GROSS"
    message = "The net (cleaned) weight can't be more than the gross weight."


class NetWeightRequired(APIError):
    status_code = 400
    code = "NET_WEIGHT_REQUIRED"
    message = "This product is billed on the cleaned weight: enter the net weight too."


class YieldOutOfExpectedRange(Conflict):
    code = "YIELD_OUT_OF_EXPECTED_RANGE"
    message = "Check the weights: the yield is far from the expected yield."


class FinalQuantityAboveOrder(APIError):
    status_code = 400
    code = "FINAL_QTY_ABOVE_ORDER"
    message = "More pieces than ordered can't be billed."
