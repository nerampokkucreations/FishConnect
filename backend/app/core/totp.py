"""RFC 6238 TOTP (SHA-1, 6 digits, 30 s) for super-admin two-factor authentication.

Secrets are stored encrypted (Fernet) in ``users.totp_secret_enc``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app

from app.core.security import derive_fernet_key

STEP_S = 30
DIGITS = 6
WINDOW = 1  # accept the previous and next step to tolerate clock drift


def generate_secret() -> str:
    """160-bit base32 secret (RFC 4226 recommends >= 128 bits)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _decode_secret(secret_b32: str) -> bytes:
    padded = secret_b32.upper() + "=" * (-len(secret_b32) % 8)
    return base64.b32decode(padded)


def hotp(secret_b32: str, counter: int, digits: int = DIGITS) -> str:
    key = _decode_secret(secret_b32)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return str(code).zfill(digits)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP_S)


def totp(secret_b32: str, now: float | None = None) -> str:
    return hotp(secret_b32, current_step(now))


def verify(secret_b32: str, code: str, *, last_step: int | None, now: float | None = None):
    """Return the matched time step, or None. A step at or before ``last_step`` is rejected
    so a code can't be replayed."""
    if not code or not code.isdigit() or len(code) != DIGITS:
        return None
    step = current_step(now)
    for candidate in range(step - WINDOW, step + WINDOW + 1):
        if last_step is not None and candidate <= last_step:
            continue
        if hmac.compare_digest(hotp(secret_b32, candidate), code):
            return candidate
    return None


def provisioning_uri(secret_b32: str, account_name: str) -> str:
    issuer = current_app.config["TOTP_ISSUER"]
    query = urlencode({"secret": secret_b32, "issuer": issuer, "digits": DIGITS, "period": STEP_S})
    return f"otpauth://totp/{quote(issuer)}:{quote(account_name)}?{query}"


def _fernet() -> Fernet:
    key = current_app.config.get("TOTP_ENCRYPTION_KEY")
    return Fernet(key.encode() if key else derive_fernet_key("totp"))


def encrypt_secret(secret_b32: str) -> bytes:
    return _fernet().encrypt(secret_b32.encode("ascii"))


def decrypt_secret(token: bytes) -> str | None:
    try:
        return _fernet().decrypt(bytes(token)).decode("ascii")
    except InvalidToken, ValueError:
        return None
