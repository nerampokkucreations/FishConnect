"""Authentication error codes (stable API contract)."""

from __future__ import annotations

from app.core.errors import APIError, Conflict, Forbidden, Unauthenticated


class InvalidCredentials(Unauthenticated):
    code = "INVALID_CREDENTIALS"
    message = "The login details are incorrect."


class AccountLocked(APIError):
    status_code = 423
    code = "ACCOUNT_LOCKED"
    message = "Too many failed attempts. Try again later or reset your password."


class AccountSuspended(Forbidden):
    code = "ACCOUNT_SUSPENDED"
    message = "This account is suspended. Contact FishConnect support."


class AccountDeactivated(Forbidden):
    code = "ACCOUNT_DEACTIVATED"
    message = "This account has been deactivated by the stall owner."


class TotpRequired(Unauthenticated):
    code = "TOTP_REQUIRED"
    message = "Enter the 6-digit code from your authenticator app."


class TotpInvalid(Unauthenticated):
    code = "TOTP_INVALID"
    message = "The authenticator code is incorrect or was already used."


class SessionExpired(Unauthenticated):
    code = "SESSION_EXPIRED"
    message = "Your session has ended. Please log in again."


class TokenExpired(Unauthenticated):
    code = "TOKEN_EXPIRED"
    message = "Your access token has expired. Refresh the session and retry."


class RefreshInProgress(Conflict):
    code = "REFRESH_IN_PROGRESS"
    message = "The session was just refreshed by another request. Retry the original request."


class CsrfFailed(Forbidden):
    code = "CSRF_FAILED"
    message = "Missing or invalid CSRF token."


class PasswordChangeRequired(Forbidden):
    code = "PASSWORD_CHANGE_REQUIRED"
    message = "Set a new password before continuing."


class AccountExists(Conflict):
    code = "ACCOUNT_EXISTS"
    message = "An account with this mobile number or email already exists. Log in instead."


class TokenInvalid(APIError):
    status_code = 400
    code = "TOKEN_INVALID"
    message = "This link is invalid or has expired. Request a new one."


class InvalidCurrentPassword(APIError):
    status_code = 400
    code = "INVALID_CURRENT_PASSWORD"
    message = "The current password is incorrect."
