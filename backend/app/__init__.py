"""FishConnect API application factory."""

from __future__ import annotations

from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

import app.models  # noqa: F401  (registers every table with SQLAlchemy metadata)
from app.api import register_api
from app.config import get_config
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.core.rate_limit import limiter
from app.core.request_context import register_request_hooks
from app.extensions import cors, db, migrate
from app.modules.auth.access import init_auth
from app.modules.auth.cli import auth_cli


def create_app(env_name: str | None = None, overrides: dict | None = None) -> Flask:
    """Create and configure a Flask application.

    :param env_name: ``development``, ``testing`` or ``production``. Defaults to ``APP_ENV``.
    :param overrides: Extra config values (used by tests).
    """
    app = Flask(__name__)
    app.config.from_mapping(get_config(env_name))
    if overrides:
        app.config.update(overrides)
    app.json.sort_keys = False

    proxies = int(app.config.get("TRUSTED_PROXY_COUNT") or 0)
    if proxies > 0:
        # Trust X-Forwarded-* only from our own reverse proxy (Nginx), never more hops.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxies, x_proto=proxies, x_host=proxies)

    configure_logging(app)
    _init_extensions(app)
    register_request_hooks(app)
    init_auth(app)  # after request hooks, so CSRF errors carry a request ID
    register_error_handlers(app)
    register_api(app)
    app.cli.add_command(auth_cli)

    app.logger.info(
        "application created",
        extra={"event": "app.created", "env": app.config["ENV_NAME"]},
    )
    return app


def _init_extensions(app: Flask) -> None:
    db.init_app(app)
    migrate.init_app(app, db, compare_type=True, render_as_batch=False)
    limiter.init_app(app)

    origins = app.config["CORS_ORIGINS"]
    if origins:
        cors.init_app(
            app,
            resources={rf"{app.config['API_V1_PREFIX']}/*": {"origins": origins}},
            supports_credentials=True,  # cookie-based auth; safe only with an explicit allow-list
            methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=[
                "Content-Type",
                "X-CSRF-Token",
                "X-Tenant-ID",
                "X-Request-ID",
                "Idempotency-Key",
            ],
            expose_headers=["X-Request-ID"],
            max_age=600,
        )
