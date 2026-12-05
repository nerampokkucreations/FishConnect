"""Centralized API exceptions and JSON error handling.

Every error leaves the API in one shape::

    {"error": {"code": "VALIDATION_FAILED", "message": "...",
               "details": {...}, "request_id": "..."}}

Internal details (exception text, SQL, stack traces) are logged, never returned.
"""

from __future__ import annotations

import logging
from typing import Any

from flask import Flask, g, has_request_context, jsonify
from marshmallow import ValidationError as MarshmallowValidationError
from sqlalchemy.exc import DBAPIError, OperationalError
from werkzeug.exceptions import HTTPException

logger = logging.getLogger("fishconnect.errors")


class APIError(Exception):
    """Base class for errors that are safe to show to API clients."""

    status_code: int = 400
    code: str = "BAD_REQUEST"
    message: str = "The request could not be processed."

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message or self.message)
        if message is not None:
            self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.details = details or {}


class ValidationFailed(APIError):
    status_code = 400
    code = "VALIDATION_FAILED"
    message = "One or more fields are invalid."


class Unauthenticated(APIError):
    status_code = 401
    code = "UNAUTHENTICATED"
    message = "Authentication is required."


class Forbidden(APIError):
    status_code = 403
    code = "FORBIDDEN"
    message = "You do not have permission to perform this action."


class NotFound(APIError):
    status_code = 404
    code = "NOT_FOUND"
    message = "The requested resource was not found."


class Conflict(APIError):
    status_code = 409
    code = "CONFLICT"
    message = "The resource was changed by another request. Reload and try again."


class BusinessRuleViolation(APIError):
    """422 with a module-specific code, e.g. INSUFFICIENT_STOCK."""

    status_code = 422
    code = "BUSINESS_RULE_VIOLATION"
    message = "The request violates a business rule."


class ServiceUnavailable(APIError):
    status_code = 503
    code = "SERVICE_UNAVAILABLE"
    message = "The service is temporarily unavailable. Please try again shortly."


# Stable codes for werkzeug HTTP errors (404 for unknown routes, 405, 413, ...)
_HTTP_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    415: "UNSUPPORTED_MEDIA_TYPE",
    422: "UNPROCESSABLE_ENTITY",
    429: "RATE_LIMITED",
}


def _request_id() -> str | None:
    return getattr(g, "request_id", None) if has_request_context() else None


def error_response(
    status_code: int, code: str, message: str, details: dict[str, Any] | None = None
):
    body: dict[str, Any] = {"code": code, "message": message}
    if details:
        body["details"] = details
    request_id = _request_id()
    if request_id:
        body["request_id"] = request_id
    response = jsonify({"error": body})
    response.status_code = status_code
    return response


def register_error_handlers(app: Flask) -> None:
    @app.errorhandler(APIError)
    def handle_api_error(exc: APIError):
        if exc.status_code >= 500:
            logger.error("api error", extra={"event": "error.api", "code": exc.code})
        return error_response(exc.status_code, exc.code, exc.message, exc.details)

    @app.errorhandler(MarshmallowValidationError)
    def handle_validation_error(exc: MarshmallowValidationError):
        return error_response(
            400,
            ValidationFailed.code,
            ValidationFailed.message,
            {"fields": exc.normalized_messages()},
        )

    @app.errorhandler(HTTPException)
    def handle_http_exception(exc: HTTPException):
        status = exc.code or 500
        code = _HTTP_CODES.get(status, "HTTP_ERROR")
        response = error_response(status, code, exc.description or code)
        if status == 405:
            allow = [value for key, value in exc.get_headers() if key.lower() == "allow"]
            if allow:
                response.headers["Allow"] = allow[0]
        return response

    @app.errorhandler(OperationalError)
    @app.errorhandler(DBAPIError)
    def handle_database_error(exc: DBAPIError):
        # Connection loss, timeouts, deadlocks not handled by a service retry.
        logger.exception("database error", extra={"event": "error.database"})
        return error_response(503, ServiceUnavailable.code, ServiceUnavailable.message)

    @app.errorhandler(Exception)
    def handle_unexpected(exc: Exception):
        logger.exception("unhandled exception", extra={"event": "error.unhandled"})
        return error_response(
            500, "INTERNAL_ERROR", "An unexpected error occurred. Quote the request ID to support."
        )
