"""Fixtures for tests marked ``db`` (real MySQL test database).

* ``migrated_db`` (session): drops everything in the *test* database, then runs the real
  Alembic migrations upgrade -> downgrade -> upgrade, so migrations are tested too.
* ``db_app`` (per test): a fresh app with all non-reference tables truncated.

The app context is NOT held open while requests run: Flask would reuse it and leak ``g``
(the cached identity) between requests. Use ``with db_app.app_context():`` for DB work.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import sqlalchemy as sa

from app import create_app
from app.extensions import db
from tests.support import register_test_routes

MIGRATIONS_DIR = str(Path(__file__).resolve().parents[1] / "migrations")
REFERENCE_TABLES = {"alembic_version", "locales", "roles", "permissions", "states", "districts"}


def _assert_test_database(engine) -> None:
    name = engine.url.database or ""
    if not name.endswith("_test"):
        raise RuntimeError(f"Refusing to reset non-test database {name!r}")


@pytest.fixture(scope="session")
def migrated_db():
    if not os.environ.get("TEST_DATABASE_URL"):
        pytest.skip("TEST_DATABASE_URL not set")
    from flask_migrate import downgrade, upgrade

    application = create_app("testing")
    with application.app_context():
        _assert_test_database(db.engine)
        with db.engine.begin() as conn:
            names = [row[0] for row in conn.execute(sa.text("SHOW TABLES"))]
            conn.execute(sa.text("SET FOREIGN_KEY_CHECKS = 0"))
            for name in names:
                conn.execute(sa.text(f"DROP TABLE `{name}`"))
            conn.execute(sa.text("SET FOREIGN_KEY_CHECKS = 1"))
        upgrade(directory=MIGRATIONS_DIR)
        downgrade(directory=MIGRATIONS_DIR, revision="base")
        upgrade(directory=MIGRATIONS_DIR)
        db.engine.dispose()
    return True


def truncate_data_tables() -> None:
    with db.engine.begin() as conn:
        names = [row[0] for row in conn.execute(sa.text("SHOW TABLES"))]
        conn.execute(sa.text("SET FOREIGN_KEY_CHECKS = 0"))
        for name in names:
            if name not in REFERENCE_TABLES:
                conn.execute(sa.text(f"TRUNCATE TABLE `{name}`"))
        conn.execute(sa.text("SET FOREIGN_KEY_CHECKS = 1"))


@pytest.fixture
def db_app(migrated_db, monkeypatch, tmp_path):
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    application = create_app("testing")
    register_test_routes(application)
    with application.app_context():
        _assert_test_database(db.engine)
        truncate_data_tables()
    yield application
    with application.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def api(db_app):
    from tests.helpers import Api

    return Api(db_app.test_client())


@pytest.fixture
def make_api(db_app):
    """Independent clients (separate cookie jars) for multi-user scenarios."""
    from tests.helpers import Api

    return lambda: Api(db_app.test_client())
