"""Password hashing, password policy and opaque token helpers.

* Passwords: Argon2id (argon2-cffi). Hashes are re-computed on login when the cost
  parameters change.
* Opaque tokens (refresh, password reset, email verification): 256-bit random values.
  Only their SHA-256 hash is stored, so a database leak does not reveal usable tokens.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import string

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from flask import current_app

PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128  # bounds hashing cost; long passphrases are still allowed

# Most common passwords and obvious local patterns. Checked case-insensitively.
_COMMON_PASSWORDS = frozenset(
    [
        "12345678",
        "123456789",
        "1234567890",
        "0123456789",
        "12341234",
        "11111111",
        "00000000",
        "87654321",
        "password",
        "password1",
        "password12",
        "password123",
        "passw0rd",
        "p@ssw0rd",
        "p@ssword",
        "iloveyou",
        "qwerty123",
        "qwertyuiop",
        "qwerty12",
        "1q2w3e4r",
        "1qaz2wsx",
        "zaq12wsx",
        "asdfghjk",
        "asdf1234",
        "abcd1234",
        "abc12345",
        "abcdefgh",
        "letmein1",
        "welcome1",
        "welcome123",
        "admin123",
        "administrator",
        "sunshine",
        "princess",
        "football",
        "baseball",
        "superman",
        "starwars",
        "trustno1",
        "whatever",
        "computer",
        "internet",
        "monkey123",
        "dragon123",
        "master123",
        "michael1",
        "jennifer",
        "charlie1",
        "11223344",
        "12121212",
        "123123123",
        "1234qwer",
        "qwer1234",
        "q1w2e3r4",
        "66666666",
        "88888888",
        "99999999",
        "fishconnect",
        "fishconnect1",
        "fishconnect123",
        "fish1234",
        "meen1234",
        "kerala123",
        "kerala12",
        "india123",
        "india1234",
        "mypassword",
        "changeme",
        "changeme1",
        "default1",
        "secret123",
        "test1234",
    ]
)


class PasswordPolicyError(ValueError):
    pass


def check_password_policy(password: str, *, personal: tuple[str | None, ...] = ()) -> None:
    """Raise PasswordPolicyError if the password is not acceptable (SRS M01: >= 8 chars,
    not common). ``personal`` values (phone, email, username) must not be the password."""
    if len(password) < PASSWORD_MIN_LENGTH:
        raise PasswordPolicyError(f"Use at least {PASSWORD_MIN_LENGTH} characters.")
    if len(password) > PASSWORD_MAX_LENGTH:
        raise PasswordPolicyError(f"Use at most {PASSWORD_MAX_LENGTH} characters.")
    lowered = password.lower()
    if lowered in _COMMON_PASSWORDS or len(set(password)) < 3:
        raise PasswordPolicyError("This password is too common. Choose a less predictable one.")
    for value in personal:
        if not value:
            continue
        candidates = {value.lower(), value.lower().lstrip("+"), value.lower().split("@")[0]}
        if value.startswith("+91"):
            candidates.add(value[3:])
        if lowered in candidates:
            raise PasswordPolicyError("The password must not be your phone, email or username.")


def _hasher() -> PasswordHasher:
    cfg = current_app.config
    key = (cfg["ARGON2_TIME_COST"], cfg["ARGON2_MEMORY_KIB"], cfg["ARGON2_PARALLELISM"])
    cache = current_app.extensions.setdefault("fishconnect_password_hasher", {})
    if key not in cache:
        cache[key] = PasswordHasher(time_cost=key[0], memory_cost=key[1], parallelism=key[2])
    return cache[key]


def hash_password(password: str) -> str:
    return _hasher().hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher().verify(password_hash, password)
    except VerifyMismatchError, VerificationError, InvalidHashError:
        return False


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher().check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


def dummy_verify(password: str) -> None:
    """Spend the same time as a real verification, so unknown accounts can't be detected
    by response timing."""
    cache = current_app.extensions.setdefault("fishconnect_dummy_hash", {})
    hasher = _hasher()
    if "hash" not in cache:
        cache["hash"] = hasher.hash(secrets.token_urlsafe(16))
    verify_password(cache["hash"], password)


def generate_token() -> str:
    """256-bit URL-safe random token."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """SHA-256 hex digest used to store and look up opaque tokens."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


_TEMP_ALPHABET = "".join(c for c in string.ascii_letters + string.digits if c not in "0OoIl1")


def generate_temporary_password(length: int = 10) -> str:
    """Readable one-time password for staff accounts (no ambiguous characters)."""
    while True:
        value = "".join(secrets.choice(_TEMP_ALPHABET) for _ in range(length))
        if (
            any(c.isdigit() for c in value)
            and any(c.islower() for c in value)
            and any(c.isupper() for c in value)
        ):
            return value


def derive_key(purpose: str) -> bytes:
    """Derive a purpose-specific 32-byte key from SECRET_KEY (keys are never reused across
    purposes: JWT signing, CSRF, TOTP encryption)."""
    secret = current_app.config["SECRET_KEY"].encode("utf-8")
    return hmac.new(secret, f"fishconnect:{purpose}".encode(), hashlib.sha256).digest()


def derive_fernet_key(purpose: str) -> bytes:
    return base64.urlsafe_b64encode(derive_key(purpose))
