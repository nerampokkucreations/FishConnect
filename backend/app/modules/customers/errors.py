"""Stall customer and credit error codes (SRS M13, M14 error scenarios)."""

from __future__ import annotations

from app.core.errors import APIError, BusinessRuleViolation, Conflict, NotFound


class CustomerNotFound(NotFound):
    code = "CUSTOMER_NOT_FOUND"
    message = "Customer not found."


class CustomerDuplicate(Conflict):
    code = "CUSTOMER_DUPLICATE"
    message = "A customer with this phone number is already in your list."


class CustomerInactive(BusinessRuleViolation):
    code = "CUSTOMER_INACTIVE"
    message = "This customer is archived. Reactivate them first."


class CustomerBlocked(BusinessRuleViolation):
    code = "CUSTOMER_BLOCKED"
    message = "This customer is blocked at your stall."


class CreditNotEnabled(BusinessRuleViolation):
    code = "CREDIT_NOT_ENABLED"
    message = "Credit isn't enabled for this customer."


class CreditAlreadyEnabled(Conflict):
    code = "CREDIT_ALREADY_ENABLED"
    message = "Credit is already set up for this customer."


class CreditSuspended(BusinessRuleViolation):
    code = "CREDIT_SUSPENDED"
    message = "Credit for this customer is suspended or closed."


class CreditCustomerPhoneRequired(BusinessRuleViolation):
    code = "CREDIT_CUSTOMER_PHONE_REQUIRED"
    message = "Add the customer's phone number before enabling credit."


class CreditLimitExceeded(BusinessRuleViolation):
    code = "CREDIT_LIMIT_EXCEEDED"
    message = "This sale would take the customer over their credit limit."


class CreditOverdueBlocked(BusinessRuleViolation):
    code = "CREDIT_OVERDUE_BLOCKED"
    message = "This customer has an overdue balance. New credit is blocked until they pay."


class CreditBalanceNotZero(BusinessRuleViolation):
    code = "CREDIT_BALANCE_NOT_ZERO"
    message = "Credit can be closed only when the balance is zero."


class RepaymentTooLarge(BusinessRuleViolation):
    code = "REPAYMENT_EXCEEDS_BALANCE"
    message = "The repayment is more than the balance plus the allowed advance."


class WriteOffTooLarge(BusinessRuleViolation):
    code = "WRITE_OFF_EXCEEDS_BALANCE"
    message = "You can write off at most the outstanding balance."


class CreditOverrideNotPermitted(APIError):
    status_code = 403
    code = "CREDIT_OVERRIDE_NOT_PERMITTED"
    message = "Only the owner can approve credit above the limit."
