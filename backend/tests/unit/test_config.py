import pytest

from app import create_app
from app.config import ConfigError, get_config

VALID_DB = "mysql+pymysql://user:pass@127.0.0.1:3306/fishconnect?charset=utf8mb4"
STRONG_SECRET = "x" * 48


def test_testing_app_is_created(app):
    assert app.config["TESTING"] is True
    assert app.config["ENV_NAME"] == "testing"
    assert app.config["SECRET_KEY"]


def test_unknown_environment_is_rejected():
    with pytest.raises(ConfigError, match="Unknown APP_ENV"):
        get_config("staging-ish")


def test_development_requires_database_url(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ConfigError, match="DATABASE_URL is required"):
        get_config("development")


def test_development_generates_ephemeral_secret(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", VALID_DB)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    assert len(get_config("development")["SECRET_KEY"]) >= 32


def test_production_requires_strong_secret(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", VALID_DB)
    monkeypatch.setenv("SECRET_KEY", "short")
    with pytest.raises(ConfigError, match="SECRET_KEY"):
        get_config("production")


def test_production_rejects_wildcard_cors(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", VALID_DB)
    monkeypatch.setenv("SECRET_KEY", STRONG_SECRET)
    monkeypatch.setenv("CORS_ORIGINS", "*")
    with pytest.raises(ConfigError, match="explicit origins"):
        get_config("production")


def test_production_rejects_plain_http_origin(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", VALID_DB)
    monkeypatch.setenv("SECRET_KEY", STRONG_SECRET)
    monkeypatch.setenv("CORS_ORIGINS", "http://fishconnect.example")
    with pytest.raises(ConfigError, match="https"):
        get_config("production")


def test_production_app_with_valid_config(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", VALID_DB)
    monkeypatch.setenv("SECRET_KEY", STRONG_SECRET)
    monkeypatch.setenv("CORS_ORIGINS", "https://app.fishconnect.example")
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://app.fishconnect.example")
    app = create_app("production")
    assert app.debug is False
    assert app.config["SESSION_COOKIE_SECURE"] is True
    assert app.config["SQLALCHEMY_ENGINE_OPTIONS"]["isolation_level"] == "READ COMMITTED"
    assert app.config["AUTH_COOKIE_SECURE"] is True


def test_production_requires_https_frontend_url(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", VALID_DB)
    monkeypatch.setenv("SECRET_KEY", STRONG_SECRET)
    monkeypatch.setenv("CORS_ORIGINS", "https://app.fishconnect.example")
    monkeypatch.setenv("FRONTEND_BASE_URL", "http://app.fishconnect.example")
    with pytest.raises(ConfigError, match="FRONTEND_BASE_URL"):
        get_config("production")


def test_credentials_are_not_hardcoded(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    cfg = get_config("testing")
    assert "unconfigured" in cfg["SQLALCHEMY_DATABASE_URI"]
