"""API metadata: name and versions. Deliberately excludes environment or host details."""

from flask import Blueprint, current_app, jsonify

bp = Blueprint("meta", __name__, url_prefix="/meta")


@bp.get("")
def meta():
    return jsonify(
        {
            "name": "FishConnect API",
            "api_version": "v1",
            "app_version": current_app.config["APP_VERSION"],
        }
    )
