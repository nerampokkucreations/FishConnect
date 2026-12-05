"""Transactional outbox: messages are stored in the same transaction as the change that
caused them and delivered later by a worker (the email sender arrives with M17).

Payloads may contain one-time links. They are short-lived, single-use and stored only as
hashes elsewhere; the outbox row should be purged after delivery.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.time import utcnow
from app.extensions import db
from app.modules.platform.models import OutboxMessage

logger = logging.getLogger("fishconnect.outbox")


def enqueue_email(
    *, recipient: str, template_code: str, locale: str, payload: dict[str, Any], dedupe_key: str
) -> OutboxMessage:
    message = OutboxMessage(
        channel="EMAIL",
        recipient=recipient,
        template_code=template_code,
        locale=locale,
        payload=payload,
        dedupe_key=dedupe_key,
        next_attempt_at=utcnow(),
    )
    db.session.add(message)
    # Never log the recipient address or the payload (it may hold a one-time link).
    logger.info("email queued", extra={"event": "outbox.queued", "template": template_code})
    return message
