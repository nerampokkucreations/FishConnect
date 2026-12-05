"""API versioning.

All module blueprints are nested under a version blueprint mounted at ``/api/v1``.
A future breaking change gets ``/api/v2`` with its own blueprint list, while v1 keeps working.
"""

from __future__ import annotations

from flask import Blueprint, Flask

from app.modules import V1_BLUEPRINTS


def register_api(app: Flask) -> None:
    api_v1 = Blueprint("api_v1", __name__, url_prefix=app.config["API_V1_PREFIX"])
    for blueprint in V1_BLUEPRINTS:
        api_v1.register_blueprint(blueprint)
    app.register_blueprint(api_v1)
