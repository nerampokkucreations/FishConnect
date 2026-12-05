"""Initial database connection tests against a real MySQL 8 test database.

Run `docker compose up -d mysql` and set TEST_DATABASE_URL (see README).
"""

from decimal import Decimal

import pytest
from sqlalchemy import text

from app.extensions import db

pytestmark = pytest.mark.db


@pytest.fixture
def connection(app):
    with app.app_context(), db.engine.connect() as conn:
        yield conn


def test_select_one(connection):
    assert connection.execute(text("SELECT 1")).scalar_one() == 1


def test_server_is_mysql_8(connection):
    version = connection.execute(text("SELECT VERSION()")).scalar_one()
    assert version.startswith("8."), version


def test_connection_uses_utf8mb4(connection):
    charset = connection.execute(text("SELECT @@character_set_connection")).scalar_one()
    assert charset == "utf8mb4"


def test_session_time_zone_is_utc(connection):
    assert connection.execute(text("SELECT @@session.time_zone")).scalar_one() == "+00:00"


def test_isolation_level_is_read_committed(connection):
    level = connection.execute(text("SELECT @@transaction_isolation")).scalar_one()
    assert level == "READ-COMMITTED"


def test_malayalam_text_and_decimal_round_trip(connection):
    connection.execute(
        text(
            "CREATE TEMPORARY TABLE tmp_roundtrip ("
            " name VARCHAR(80) NOT NULL, price DECIMAL(12,2) NOT NULL, weight_g INT NOT NULL"
            ") CHARACTER SET utf8mb4"
        )
    )
    connection.execute(
        text("INSERT INTO tmp_roundtrip VALUES (:n, :p, :w)"),
        {"n": "അയല — ഇടത്തരം", "p": Decimal("254.40"), "w": 1060},
    )
    row = connection.execute(text("SELECT name, price, weight_g FROM tmp_roundtrip")).one()
    assert row.name == "അയല — ഇടത്തരം"
    assert row.price == Decimal("254.40")
    assert row.weight_g == 1060


def test_transaction_rollback(connection):
    connection.execute(text("CREATE TEMPORARY TABLE tmp_tx (id INT PRIMARY KEY) ENGINE=InnoDB"))
    connection.commit()
    transaction = connection.begin()
    connection.execute(text("INSERT INTO tmp_tx VALUES (1)"))
    transaction.rollback()
    assert connection.execute(text("SELECT COUNT(*) FROM tmp_tx")).scalar_one() == 0


def test_check_constraints_are_enforced(connection):
    connection.execute(
        text("CREATE TEMPORARY TABLE tmp_ck (qty INT NOT NULL, CONSTRAINT ck_qty CHECK (qty >= 0))")
    )
    with pytest.raises(Exception, match="ck_qty"):
        connection.execute(text("INSERT INTO tmp_ck VALUES (-1)"))


def test_readiness_endpoint_with_database(client):
    response = client.get("/api/v1/health/ready")
    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "ok"
    assert body["checks"]["database"]["status"] == "ok"
