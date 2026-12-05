"""Structured logging.

* ``LOG_FORMAT=json`` (default outside development): one JSON object per line on stdout,
  suitable for Docker log drivers and log shipping.
* ``LOG_FORMAT=text``: readable single-line logs for local development.

Every record carries the current ``request_id`` when emitted inside a request.
Never log passwords, tokens, OTPs or full personal data.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime

from flask import Flask, g, has_request_context

# Attributes present on every LogRecord; anything else was passed via `extra=`.
_STANDARD_ATTRS = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys()) | {
    "message",
    "asctime",
    "request_id",
}

_HANDLER_MARK = "_fishconnect_handler"


class RequestIdFilter(logging.Filter):
    """Attach the request ID (or '-') to every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        request_id = None
        if has_request_context():
            request_id = getattr(g, "request_id", None)
        record.request_id = request_id or "-"
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", "-"),
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                entry[key] = value
        if record.exc_info:
            entry["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
            entry["exc_message"] = str(record.exc_info[1])
            entry["stack"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)-7s [%(request_id)s] %(name)s: %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        extras = {
            k: v
            for k, v in record.__dict__.items()
            if k not in _STANDARD_ATTRS and not k.startswith("_")
        }
        return f"{base} {extras}" if extras else base


def configure_logging(app: Flask) -> None:
    level = getattr(logging, str(app.config["LOG_LEVEL"]).upper(), logging.INFO)
    formatter: logging.Formatter = (
        TextFormatter() if app.config["LOG_FORMAT"] == "text" else JsonFormatter()
    )

    root = logging.getLogger()
    # Idempotent: replace only our own handler (create_app may run many times in tests).
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_MARK, False):
            root.removeHandler(handler)

    handler = logging.StreamHandler(sys.stdout)
    setattr(handler, _HANDLER_MARK, True)
    handler.setFormatter(formatter)
    handler.addFilter(RequestIdFilter())
    root.addHandler(handler)
    root.setLevel(level)

    # Flask's own logger propagates to root instead of using its default stderr handler.
    app.logger.handlers.clear()
    app.logger.propagate = True
    app.logger.setLevel(level)

    # We emit our own access log; keep werkzeug's dev-server log quiet outside debug.
    logging.getLogger("werkzeug").setLevel(logging.INFO if app.debug else logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
