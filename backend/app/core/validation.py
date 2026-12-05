"""Request validation with marshmallow schemas.

Usage::

    class CreateThingSchema(BaseSchema):
        name = fields.String(required=True, validate=validate.Length(min=2, max=80))

    @bp.post("/things")
    @validate_json(CreateThingSchema)
    def create_thing(body: dict): ...

Validation errors are raised as marshmallow ``ValidationError`` and rendered by the
central handler as ``400 VALIDATION_FAILED`` with per-field messages.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any

from flask import request
from marshmallow import RAISE, Schema

from app.core.errors import APIError


class BaseSchema(Schema):
    """Base schema: unknown fields are rejected, never silently ignored."""

    class Meta:
        unknown = RAISE


class UnsupportedMediaType(APIError):
    status_code = 415
    code = "UNSUPPORTED_MEDIA_TYPE"
    message = "Content-Type must be application/json."


class InvalidJSON(APIError):
    status_code = 400
    code = "INVALID_JSON"
    message = "The request body is not valid JSON."


def validate_json(schema_cls: type[Schema], *, partial: bool = False) -> Callable:
    """Validate the JSON body and pass the cleaned data as the ``body`` keyword argument."""

    def decorator(view: Callable) -> Callable:
        @wraps(view)
        def wrapper(*args: Any, **kwargs: Any):
            if not request.is_json:
                raise UnsupportedMediaType()
            payload = request.get_json(silent=True)
            if payload is None:
                raise InvalidJSON()
            kwargs["body"] = schema_cls().load(payload, partial=partial)
            return view(*args, **kwargs)

        return wrapper

    return decorator


def validate_query(schema_cls: type[Schema]) -> Callable:
    """Validate query-string parameters and pass them as the ``query`` keyword argument."""

    def decorator(view: Callable) -> Callable:
        @wraps(view)
        def wrapper(*args: Any, **kwargs: Any):
            kwargs["query"] = schema_cls().load(request.args.to_dict(flat=True))
            return view(*args, **kwargs)

        return wrapper

    return decorator
