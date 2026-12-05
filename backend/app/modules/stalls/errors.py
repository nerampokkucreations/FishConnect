"""Stall error codes (SRS M01/M02 error scenarios)."""

from __future__ import annotations

from app.core.errors import APIError, BusinessRuleViolation, Conflict, NotFound


class StallNotFound(NotFound):
    code = "STALL_NOT_FOUND"
    message = "Stall not found."


class StallExists(Conflict):
    code = "STALL_EXISTS"
    message = "This business already has a stall."


class LocationOutOfRegion(APIError):
    status_code = 400
    code = "LOCATION_OUT_OF_REGION"
    message = "We currently serve Kerala only."


class ReverificationRequired(BusinessRuleViolation):
    code = "REVERIFICATION_REQUIRED"
    message = (
        "Business name, address, map location and FSSAI number are verified by FishConnect. "
        "Contact support to change them."
    )


class HoursOverlap(APIError):
    status_code = 400
    code = "HOURS_OVERLAP"
    message = "Opening sessions on the same day must not overlap."


class FeeBandsInvalid(APIError):
    status_code = 400
    code = "FEE_BANDS_INVALID"
    message = "Delivery fee bands must start at 0 m, have no gaps or overlaps and cover the radius."


class ValueExceedsPlatformLimit(APIError):
    status_code = 400
    code = "VALUE_EXCEEDS_PLATFORM_LIMIT"
    message = "A value is above the platform limit."


class NoFulfilmentMode(BusinessRuleViolation):
    code = "NO_FULFILMENT_MODE"
    message = "An active stall must offer pickup, delivery or both."


class PhotoLimitReached(BusinessRuleViolation):
    code = "PHOTO_LIMIT_REACHED"
    message = "The photo gallery is full. Remove a photo first."


class SubmissionIncomplete(BusinessRuleViolation):
    code = "SUBMISSION_INCOMPLETE"
    message = "Complete the checklist before submitting."


class EmailNotVerified(BusinessRuleViolation):
    code = "EMAIL_NOT_VERIFIED"
    message = "Verify your email address before submitting."


class ResubmitTooSoon(BusinessRuleViolation):
    code = "RESUBMIT_TOO_SOON"
    message = "A rejected stall can be resubmitted 7 days after the decision."


class InvalidTransition(Conflict):
    code = "INVALID_TRANSITION"
    message = "This action is not possible in the stall's current state."
