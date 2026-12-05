"""Health checks.

* ``GET /api/v1/health/live``  — liveness: the process is up and serving requests.
  Never touches dependencies, so a database outage does not restart the container.
* ``GET /api/v1/health/ready`` — readiness: dependencies (MySQL) are reachable.
  Returns 503 when not ready. No internal error details are exposed.
"""

from __future__ import annotations

import logging
import time

from flask import Blueprint, jsonify

from app.modules.health import services

logger = logging.getLogger("fishconnect.health")

bp = Blueprint("health", __name__, url_prefix="/health")


@bp.get("/live")
def live():
    return jsonify({"status": "ok"})


@bp.get("/ready")
def ready():
    started = time.perf_counter()
    database_ok = services.database_is_reachable()
    latency_ms = round((time.perf_counter() - started) * 1000, 1)

    checks = {"database": {"status": "ok" if database_ok else "error", "latency_ms": latency_ms}}
    if database_ok:
        return jsonify({"status": "ok", "checks": checks})
    return jsonify({"status": "unavailable", "checks": checks}), 503
