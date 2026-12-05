"""Audit trail writer (SRS NFR-09). Rows are added to the caller's transaction, so an audit
entry is committed if and only if the audited change is committed."""

from __future__ import annotations

import ipaddress
from typing import Any

from flask import g, has_request_context, request

from app.extensions import db
from app.modules.platform.models import AuditLog


def packed_ip(value: str | None) -> bytes | None:
    if not value:
        return None
    try:
        return ipaddress.ip_address(value).packed
    except ValueError:
        return None


def write_audit(
    action: str,
    *,
    entity_type: str,
    entity_id: int | None = None,
    entity_public_id: str | None = None,
    actor_user_id: int | None = None,
    actor_role: str = "SYSTEM",
    tenant_id: int | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    reason: str | None = None,
) -> AuditLog:
    """Never pass secrets (passwords, tokens, TOTP secrets) in ``before``/``after``."""
    entry = AuditLog(
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role[:12],
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        entity_public_id=entity_public_id,
        before_data=before,
        after_data=after,
        reason=reason[:300] if reason else None,
    )
    if has_request_context():
        entry.ip_address = packed_ip(request.remote_addr)
        entry.request_id = getattr(g, "request_id", None)
    db.session.add(entry)
    return entry
