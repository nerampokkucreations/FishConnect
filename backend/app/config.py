"""Environment-specific configuration.

All secrets and connection strings come from environment variables. Nothing here
contains credentials. In development, a `.env` file is loaded by `wsgi.py` and the
Flask CLI (python-dotenv); in production the variables are provided by the
container/runtime.
"""

from __future__ import annotations

import os
import secrets
from typing import ClassVar


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or unsafe."""


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def _env_list(name: str) -> list[str]:
    raw = _env(name)
    if raw is None:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


class BaseConfig:
    """Settings shared by every environment."""

    ENV_NAME: ClassVar[str] = "base"

    # Flask
    SECRET_KEY: str | None = None
    JSON_SORT_KEYS = False
    MAX_CONTENT_LENGTH = 1 * 1024 * 1024  # 1 MiB for JSON APIs; uploads get their own limit later

    # API
    API_V1_PREFIX = "/api/v1"
    APP_VERSION = _env("APP_VERSION", "0.1.0")

    # Database
    SQLALCHEMY_DATABASE_URI: str | None = None
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_RECORD_QUERIES = False
    DB_CONNECT_TIMEOUT_S = _env_int("DB_CONNECT_TIMEOUT_S", 5)

    # Logging
    LOG_LEVEL = _env("LOG_LEVEL", "INFO")
    LOG_FORMAT = _env("LOG_FORMAT", "json")  # json | text

    # CORS: explicit allow-list only. Empty list = CORS disabled (same-origin via Nginx).
    CORS_ORIGINS: ClassVar[tuple[str, ...]] = ()  # resolved from env in load()

    @classmethod
    def engine_options(cls) -> dict:
        """SQLAlchemy engine options for MySQL 8 (PyMySQL driver)."""
        return {
            "pool_pre_ping": True,
            "pool_recycle": _env_int("DB_POOL_RECYCLE_S", 280),
            "pool_size": _env_int("DB_POOL_SIZE", 5),
            "max_overflow": _env_int("DB_MAX_OVERFLOW", 5),
            "pool_timeout": _env_int("DB_POOL_TIMEOUT_S", 10),
            # Design doc §6.4 / §11: READ COMMITTED for app sessions, UTC session time zone.
            "isolation_level": "READ COMMITTED",
            "connect_args": {
                "connect_timeout": cls.DB_CONNECT_TIMEOUT_S,
                "init_command": "SET time_zone = '+00:00'",
                "charset": "utf8mb4",
            },
        }

    @classmethod
    def load(cls) -> dict:
        """Build the final config mapping, resolving environment variables at call time."""
        cfg = {key: getattr(cls, key) for key in dir(cls) if key.isupper()}
        cfg["ENV_NAME"] = cls.ENV_NAME
        cfg["SECRET_KEY"] = _env("SECRET_KEY")
        cfg["SQLALCHEMY_DATABASE_URI"] = cls.database_url()
        cfg["SQLALCHEMY_ENGINE_OPTIONS"] = cls.engine_options()
        cfg["LOG_LEVEL"] = _env("LOG_LEVEL", cls.LOG_LEVEL)
        cfg["LOG_FORMAT"] = _env("LOG_FORMAT", cls.LOG_FORMAT)
        cfg["CORS_ORIGINS"] = _env_list("CORS_ORIGINS")
        cls.validate(cfg)
        return cfg

    @classmethod
    def database_url(cls) -> str | None:
        return _env("DATABASE_URL")

    @classmethod
    def validate(cls, cfg: dict) -> None:
        if not cfg["SQLALCHEMY_DATABASE_URI"]:
            raise ConfigError(f"DATABASE_URL is required for the {cls.ENV_NAME} environment")
        if "*" in cfg["CORS_ORIGINS"]:
            raise ConfigError("CORS_ORIGINS must list explicit origins; '*' is not allowed")
        for origin in cfg["CORS_ORIGINS"]:
            if not origin.startswith(("http://", "https://")):
                raise ConfigError(
                    f"Invalid CORS origin {origin!r}: must start with http:// or https://"
                )


class DevelopmentConfig(BaseConfig):
    ENV_NAME = "development"
    DEBUG = True
    LOG_FORMAT = "text"
    LOG_LEVEL = "DEBUG"

    @classmethod
    def validate(cls, cfg: dict) -> None:
        super().validate(cfg)
        if not cfg["SECRET_KEY"]:
            # Ephemeral key: sessions/tokens reset on restart. Never used in production.
            cfg["SECRET_KEY"] = secrets.token_urlsafe(48)


class TestingConfig(BaseConfig):
    ENV_NAME = "testing"
    TESTING = True
    LOG_LEVEL = "WARNING"

    @classmethod
    def database_url(cls) -> str | None:
        return _env("TEST_DATABASE_URL")

    @classmethod
    def validate(cls, cfg: dict) -> None:
        if not cfg["SECRET_KEY"]:
            cfg["SECRET_KEY"] = secrets.token_urlsafe(48)
        if not cfg["SQLALCHEMY_DATABASE_URI"]:
            # Unit tests run without a database; DB tests are skipped (see tests/conftest.py).
            cfg["SQLALCHEMY_DATABASE_URI"] = "mysql+pymysql://unconfigured@127.0.0.1:1/unconfigured"
        if "*" in cfg["CORS_ORIGINS"]:
            raise ConfigError("CORS_ORIGINS must list explicit origins; '*' is not allowed")


class ProductionConfig(BaseConfig):
    ENV_NAME = "production"
    DEBUG = False
    PREFERRED_URL_SCHEME = "https"

    @classmethod
    def validate(cls, cfg: dict) -> None:
        super().validate(cfg)
        key = cfg["SECRET_KEY"]
        if not key or len(key) < 32:
            raise ConfigError("SECRET_KEY must be set to at least 32 characters in production")
        for origin in cfg["CORS_ORIGINS"]:
            if not origin.startswith("https://"):
                raise ConfigError(f"Production CORS origin {origin!r} must use https://")
        if not cfg["SQLALCHEMY_DATABASE_URI"].startswith("mysql+pymysql://"):
            raise ConfigError("DATABASE_URL must use the mysql+pymysql:// driver")
        cfg["SESSION_COOKIE_SECURE"] = True
        cfg["SESSION_COOKIE_HTTPONLY"] = True
        cfg["SESSION_COOKIE_SAMESITE"] = "Lax"
        cfg["PROPAGATE_EXCEPTIONS"] = False


CONFIGS: dict[str, type[BaseConfig]] = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
}


def get_config(env_name: str | None = None) -> dict:
    name = (env_name or _env("APP_ENV", "development")).lower()
    try:
        config_cls = CONFIGS[name]
    except KeyError as exc:
        raise ConfigError(f"Unknown APP_ENV {name!r}; expected one of {sorted(CONFIGS)}") from exc
    return config_cls.load()
