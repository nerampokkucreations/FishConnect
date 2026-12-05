"""Time helpers. The database stores naive UTC DATETIME(6) values (session time zone +00:00)."""

from __future__ import annotations

from datetime import UTC, datetime


def utcnow() -> datetime:
    """Current UTC time as a naive datetime, matching MySQL DATETIME(6) columns."""
    return datetime.now(UTC).replace(tzinfo=None)
