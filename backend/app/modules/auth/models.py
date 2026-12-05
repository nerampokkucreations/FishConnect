"""Identity models: users, sessions (refresh tokens) and single-use tokens.

DDL source: docs/DATABASE_DESIGN.md §5.1-5.2. Deviations (documented in the migration):
* users.totp_last_step: last accepted TOTP time step, to reject replayed codes.
* users business counters (no_show_count_30d, completed_orders_count) arrive with orders.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.models_common import (
    BigId,
    DateTime6,
    SmallId,
    ascii_char,
    created_at_column,
    pk_column,
    public_id_column,
    updated_at_column,
)


class PlatformRole:
    CUSTOMER = "CUSTOMER"
    SUPER_ADMIN = "SUPER_ADMIN"
    NONE = "NONE"  # staff-only accounts: access comes only from tenant memberships


class UserStatus:
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    DELETED = "DELETED"


class TokenPurpose:
    EMAIL_VERIFY = "EMAIL_VERIFY"
    PASSWORD_RESET = "PASSWORD_RESET"  # noqa: S105 (a token purpose, not a password)
    PHONE_OTP = "PHONE_OTP"
    INVITE = "INVITE"


class Locale(db.Model):
    __tablename__ = "locales"

    code: Mapped[str] = mapped_column(sa.String(8), primary_key=True)
    name: Mapped[str] = mapped_column(sa.String(50), nullable=False)
    is_enabled: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.text("1")
    )
    sort_order: Mapped[int] = mapped_column(
        sa.SmallInteger, nullable=False, default=0, server_default=sa.text("0")
    )


class User(db.Model):
    __tablename__ = "users"
    __table_args__ = (
        sa.CheckConstraint(
            "platform_role IN ('CUSTOMER','SUPER_ADMIN','NONE')", name="platform_role"
        ),
        sa.CheckConstraint("status IN ('ACTIVE','SUSPENDED','DELETED')", name="status"),
        sa.CheckConstraint(
            "phone_e164 IS NOT NULL OR email IS NOT NULL OR username IS NOT NULL",
            name="login_id",
        ),
    )

    id = pk_column()
    public_id = public_id_column()
    phone_e164: Mapped[str | None] = mapped_column(sa.String(16), unique=True)
    email: Mapped[str | None] = mapped_column(sa.String(254), unique=True)
    username: Mapped[str | None] = mapped_column(sa.String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    preferred_locale: Mapped[str] = mapped_column(
        sa.String(8),
        sa.ForeignKey("locales.code"),
        nullable=False,
        default="en",
        server_default="en",
    )
    platform_role: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default=PlatformRole.CUSTOMER, server_default="CUSTOMER"
    )
    status: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default=UserStatus.ACTIVE, server_default="ACTIVE"
    )
    phone_verified_at = sa.Column(DateTime6)
    email_verified_at = sa.Column(DateTime6)
    must_change_password: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.text("0")
    )
    failed_login_count: Mapped[int] = mapped_column(
        SmallId, nullable=False, default=0, server_default=sa.text("0")
    )
    locked_until = sa.Column(DateTime6)
    last_login_at = sa.Column(DateTime6)
    totp_secret_enc = sa.Column(sa.VARBINARY(255))  # Fernet-encrypted
    totp_last_step = sa.Column(BigId)
    terms_version: Mapped[str | None] = mapped_column(sa.String(20))
    terms_accepted_at = sa.Column(DateTime6)
    anonymized_at = sa.Column(DateTime6)
    created_at = created_at_column()
    updated_at = updated_at_column()

    @property
    def is_active(self) -> bool:
        return self.status == UserStatus.ACTIVE


class AuthSession(db.Model):
    """One row per refresh token. Rotation adds a row to the same ``family_id`` (the login
    session) and revokes the previous one. Access JWTs reference the family."""

    __tablename__ = "auth_sessions"
    __table_args__ = (
        sa.Index("ix_auth_sessions_user_id_revoked_at", "user_id", "revoked_at"),
        sa.Index("ix_auth_sessions_family_id", "family_id"),
    )

    id = pk_column()
    user_id = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    family_id = sa.Column(ascii_char(26), nullable=False)
    refresh_token_hash = sa.Column(ascii_char(64), nullable=False, unique=True)
    user_agent: Mapped[str | None] = mapped_column(sa.String(255))
    ip_address = sa.Column(sa.VARBINARY(16))
    created_at = created_at_column()
    last_used_at = sa.Column(DateTime6)
    expires_at = sa.Column(DateTime6, nullable=False)
    revoked_at = sa.Column(DateTime6)
    revoked_reason: Mapped[str | None] = mapped_column(sa.String(40))


class AuthToken(db.Model):
    """Single-use tokens (email verification, password reset). Only the hash is stored."""

    __tablename__ = "auth_tokens"
    __table_args__ = (
        sa.UniqueConstraint("purpose", "token_hash"),
        sa.Index("ix_auth_tokens_user_id_purpose", "user_id", "purpose"),
        sa.CheckConstraint(
            "purpose IN ('EMAIL_VERIFY','PASSWORD_RESET','PHONE_OTP','INVITE')", name="purpose"
        ),
    )

    id = pk_column()
    user_id = sa.Column(BigId, sa.ForeignKey("users.id"), nullable=False)
    purpose: Mapped[str] = mapped_column(sa.String(20), nullable=False)
    token_hash = sa.Column(ascii_char(64), nullable=False)
    expires_at = sa.Column(DateTime6, nullable=False)
    used_at = sa.Column(DateTime6)
    created_at = created_at_column()
