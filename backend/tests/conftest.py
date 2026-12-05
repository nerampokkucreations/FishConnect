"""Shared pytest fixtures.

Unit tests need no database. Tests marked ``db`` require TEST_DATABASE_URL pointing at a
MySQL 8 test database (see README: `docker compose up -d mysql`). They are skipped, with
a clear reason, when it is not configured.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from dotenv import load_dotenv

# Local convenience: pick up TEST_DATABASE_URL from backend/.env (never overrides real env vars).
load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)

from app import create_app  # noqa: E402
from tests.support import register_test_routes  # noqa: E402

pytest_plugins = ["tests.db_fixtures"]

UNREACHABLE_DB_URL = "mysql+pymysql://nobody:nopass@127.0.0.1:1/none?charset=utf8mb4"


def pytest_collection_modifyitems(config, items):
    if os.environ.get("TEST_DATABASE_URL"):
        return
    skip_db = pytest.mark.skip(
        reason=(
            "TEST_DATABASE_URL not set — start MySQL (docker compose up -d mysql) and configure it"
        )
    )
    for item in items:
        if "db" in item.keywords:
            item.add_marker(skip_db)


@pytest.fixture
def app(monkeypatch):
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    application = create_app("testing")
    register_test_routes(application)
    return application


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def make_app(monkeypatch):
    """Factory for apps with custom environment variables or config overrides."""

    def _make(env: dict[str, str] | None = None, overrides: dict | None = None, name="testing"):
        for key, value in (env or {}).items():
            monkeypatch.setenv(key, value)
        application = create_app(name, overrides=overrides)
        register_test_routes(application)
        return application

    return _make


@pytest.fixture
def unreachable_db_app(make_app):
    from app.config import TestingConfig

    options = TestingConfig.engine_options()
    options["connect_args"]["connect_timeout"] = 2
    return make_app(
        overrides={
            "SQLALCHEMY_DATABASE_URI": UNREACHABLE_DB_URL,
            "SQLALCHEMY_ENGINE_OPTIONS": options,
        }
    )
