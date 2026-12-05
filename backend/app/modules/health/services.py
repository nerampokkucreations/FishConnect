"""Dependency probes used by the readiness endpoint."""

from __future__ import annotations

import logging

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.extensions import db

logger = logging.getLogger("fishconnect.health")


def database_is_reachable() -> bool:
    """Run ``SELECT 1`` on a pooled connection. Failures are logged, not raised."""
    try:
        with db.engine.connect() as connection:
            return connection.execute(text("SELECT 1")).scalar_one() == 1
    except SQLAlchemyError as exc:
        logger.warning(
            "database readiness check failed",
            extra={"event": "health.db_unreachable", "error_type": type(exc).__name__},
        )
        return False
