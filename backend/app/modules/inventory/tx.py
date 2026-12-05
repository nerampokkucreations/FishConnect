"""Atomic stock transactions with deadlock retry (DATABASE_DESIGN §6.4).

``atomic(work)`` runs ``work`` and commits once. Any exception rolls back everything the
transaction wrote - documents, batches, movements and stock levels alike - so a failed
posting never leaves partial stock changes. A deadlock (MySQL 1213) or lock-wait timeout
(1205) retries the whole transaction up to three times with jitter, then STOCK_CONFLICT.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable

from sqlalchemy.exc import OperationalError

from app.extensions import db
from app.modules.inventory.errors import StockConflict

RETRYABLE = {1205, 1213}  # lock wait timeout, deadlock
ATTEMPTS = 3


def mysql_error_code(exc: Exception) -> int | None:
    orig = getattr(exc, "orig", None)
    args = getattr(orig, "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def atomic[T](work: Callable[[], T], *, attempts: int = ATTEMPTS) -> T:
    for attempt in range(1, attempts + 1):
        try:
            result = work()
            db.session.commit()
            return result
        except OperationalError as exc:
            db.session.rollback()
            if mysql_error_code(exc) not in RETRYABLE:
                raise
            if attempt == attempts:
                raise StockConflict() from exc
            time.sleep(random.uniform(0.01, 0.05) * attempt)  # noqa: S311 - jitter only
        except BaseException:
            db.session.rollback()
            raise
    raise AssertionError("unreachable")
