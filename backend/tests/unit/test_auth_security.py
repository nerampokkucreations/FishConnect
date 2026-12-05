"""Unit tests for security primitives (no database)."""

import base64
import json
import time

import jwt
import pytest

from app.core import totp
from app.core.ids import is_ulid, new_ulid
from app.core.security import (
    PasswordPolicyError,
    check_password_policy,
    generate_temporary_password,
    generate_token,
    hash_password,
    hash_token,
    password_needs_rehash,
    verify_password,
)
from app.modules.auth.schemas import normalize_phone
from app.modules.auth.tokens import csrf_token_for, decode_access_token

# RFC 6238 Appendix B, SHA-1 seed "12345678901234567890"
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize(
    ("timestamp", "expected"),
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
    ],
)
def test_totp_matches_rfc6238_vectors(timestamp, expected):
    assert totp.hotp(RFC_SECRET, timestamp // 30, digits=8) == expected


def test_totp_verify_window_and_replay_protection():
    secret = totp.generate_secret()
    now = 1_800_000_000.0
    step = totp.current_step(now)
    assert totp.verify(secret, totp.totp(secret, now), last_step=None, now=now) == step
    # previous step accepted (clock drift), two steps back is not
    assert totp.verify(secret, totp.totp(secret, now - 30), last_step=None, now=now) == step - 1
    assert totp.verify(secret, totp.totp(secret, now - 60), last_step=None, now=now) is None
    # replay: a step at or before the last accepted one is rejected
    assert totp.verify(secret, totp.totp(secret, now), last_step=step, now=now) is None
    for bad in ("", "12345", "abcdef", "1234567"):
        assert totp.verify(secret, bad, last_step=None, now=now) is None


def test_totp_secret_encryption_roundtrip(app):
    with app.app_context():
        secret = totp.generate_secret()
        token = totp.encrypt_secret(secret)
        assert secret.encode() not in token
        assert totp.decrypt_secret(token) == secret
        assert totp.decrypt_secret(b"not-a-fernet-token") is None
        uri = totp.provisioning_uri(secret, "ops@example.com")
        assert uri.startswith("otpauth://totp/FishConnect:ops%40example.com?secret=")


def test_ulid_format_uniqueness_and_order():
    ids = [new_ulid(1_700_000_000_000 + i) for i in range(50)]
    assert all(is_ulid(i) for i in ids)
    assert ids == sorted(ids)
    assert len({new_ulid() for _ in range(1000)}) == 1000
    assert not is_ulid("not-a-ulid") and not is_ulid("8" * 26)


@pytest.mark.parametrize(
    "password", ["short1!", "password123", "12345678", "aaaaaaaaaa", "Fishconnect123"]
)
def test_password_policy_rejects_weak_passwords(password):
    with pytest.raises(PasswordPolicyError):
        check_password_policy(password)


def test_password_policy_rejects_personal_data_and_accepts_strong():
    with pytest.raises(PasswordPolicyError):
        check_password_policy("9847000001", personal=("+919847000001",))
    with pytest.raises(PasswordPolicyError):
        check_password_policy("anitha.k", personal=("anitha.k@example.com",))
    check_password_policy("Karimeen#2026", personal=("+919847000001", "a@example.com"))
    with pytest.raises(PasswordPolicyError):
        check_password_policy("x" * 129)


def test_argon2id_hashing(app):
    with app.app_context():
        hashed = hash_password("Karimeen#2026")
        assert hashed.startswith("$argon2id$")
        assert verify_password(hashed, "Karimeen#2026")
        assert not verify_password(hashed, "karimeen#2026")
        assert not verify_password("garbage", "Karimeen#2026")
        assert not password_needs_rehash(hashed)
        app.config["ARGON2_TIME_COST"] = 2
        assert password_needs_rehash(hashed)


def test_opaque_tokens_are_random_and_hashed():
    token = generate_token()
    assert len(token) >= 43 and token != generate_token()
    assert len(hash_token(token)) == 64 and hash_token(token) != token


def test_temporary_password_shape():
    for _ in range(50):
        value = generate_temporary_password()
        assert len(value) == 10
        assert any(c.isdigit() for c in value) and any(c.isupper() for c in value)
        assert not set(value) & set("0OoIl1")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("9847000001", "+919847000001"),
        ("+91 98470 00001", "+919847000001"),
        ("919847000001", "+919847000001"),
        ("09847000001", "+919847000001"),
        ("98470-00001", "+919847000001"),
        ("5847000001", None),  # must start 6-9
        ("984700001", None),
        ("+1 2025550123", None),
        ("abc", None),
    ],
)
def test_phone_normalization(raw, expected):
    assert normalize_phone(raw) == expected


def test_csrf_token_bound_to_session_and_secret(make_app):
    first = make_app(overrides={"SECRET_KEY": "a" * 48})
    second = make_app(overrides={"SECRET_KEY": "b" * 48})
    with first.app_context():
        token = csrf_token_for("01JABCDEFGHJKMNPQRSTVWXYZ0")
        assert token == csrf_token_for("01JABCDEFGHJKMNPQRSTVWXYZ0")
        assert token != csrf_token_for("01JABCDEFGHJKMNPQRSTVWXYZ1")
    with second.app_context():
        assert token != csrf_token_for("01JABCDEFGHJKMNPQRSTVWXYZ0")


def _claims(**extra):
    now = int(time.time())
    base = {"iss": "fishconnect", "sub": "U", "sid": "S", "typ": "access", "iat": now}
    base["exp"] = now + 60
    base.update(extra)
    return base


def test_access_token_validation_rejects_forgeries(app):
    from app.core.security import derive_key

    with app.app_context():
        key = derive_key("jwt-access")
        assert decode_access_token(jwt.encode(_claims(), key, algorithm="HS256"))["sub"] == "U"
        forged = [
            jwt.encode(_claims(), "wrong-key-" * 4, algorithm="HS256"),  # wrong key
            jwt.encode(_claims(typ="refresh"), key, algorithm="HS256"),  # wrong type
            jwt.encode(_claims(iss="evil"), key, algorithm="HS256"),  # wrong issuer
            jwt.encode({k: v for k, v in _claims().items() if k != "sid"}, key, "HS256"),
            jwt.encode(_claims(), key * 2, algorithm="HS512"),  # algorithm not allowed
        ]
        header = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).rstrip(b"=")
        payload = base64.urlsafe_b64encode(json.dumps(_claims()).encode()).rstrip(b"=")
        forged.append(f"{header.decode()}.{payload.decode()}.")  # alg=none
        for token in forged:
            with pytest.raises(jwt.InvalidTokenError):
                decode_access_token(token)
        expired = jwt.encode(_claims(exp=int(time.time()) - 60), key, algorithm="HS256")
        with pytest.raises(jwt.ExpiredSignatureError):
            decode_access_token(expired)


def test_protected_endpoint_without_cookie_is_401(client):
    response = client.get("/api/v1/auth/me")
    assert response.status_code == 401
    assert response.get_json()["error"]["code"] == "UNAUTHENTICATED"


def test_unsafe_request_with_auth_cookie_but_no_csrf_header_is_403(client):
    client.set_cookie("fc_access", "anything", path="/api")
    client.set_cookie("fc_csrf", "token", path="/")
    response = client.post("/api/v1/auth/logout-all")
    assert response.status_code == 403
    assert response.get_json()["error"]["code"] == "CSRF_FAILED"
    response = client.post("/api/v1/auth/logout-all", headers={"X-CSRF-Token": "other"})
    assert response.get_json()["error"]["code"] == "CSRF_FAILED"


def test_garbage_access_cookie_is_401(client):
    client.set_cookie("fc_access", "not.a.jwt", path="/api")
    response = client.get("/api/v1/auth/me")
    assert response.status_code == 401
