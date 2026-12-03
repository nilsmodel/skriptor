"""CSRF double-submit token logic."""

import hashlib
import hmac
from types import SimpleNamespace

import pytest

from app.config import settings
from app.security import csrf, keys

pytestmark = pytest.mark.unit


class _Headers(dict):
    def get(self, k, default=None):
        return super().get(k.lower(), default)


def _req(origin=None, header=None, cookie=None):
    h = _Headers()
    if origin is not None:
        h["origin"] = origin
    if header is not None:
        h[csrf.CSRF_HEADER.lower()] = header
    cookies = {}
    if cookie is not None:
        cookies[settings.effective_csrf_cookie_name] = cookie
    return SimpleNamespace(headers=h, cookies=cookies)


def test_make_token_deterministic_and_bound():
    t1 = csrf.make_token("sid1", "secretA")
    assert t1 == csrf.make_token("sid1", "secretA")
    assert t1 != csrf.make_token("sid2", "secretA")
    assert t1 != csrf.make_token("sid1", "secretB")


def test_validate_happy_path():
    token = csrf.make_token("sid1", "secretA")
    req = _req(origin=settings.app_public_url, header=token, cookie=token)
    assert csrf.validate(req, "sid1", "secretA") is True


def test_validate_rejects_bad_origin():
    token = csrf.make_token("sid1", "secretA")
    req = _req(origin="https://evil.example", header=token, cookie=token)
    assert csrf.validate(req, "sid1", "secretA") is False


def test_validate_rejects_header_cookie_mismatch():
    token = csrf.make_token("sid1", "secretA")
    req = _req(origin=settings.app_public_url, header=token, cookie="different")
    assert csrf.validate(req, "sid1", "secretA") is False


def test_validate_rejects_missing_header():
    token = csrf.make_token("sid1", "secretA")
    req = _req(origin=settings.app_public_url, header=None, cookie=token)
    assert csrf.validate(req, "sid1", "secretA") is False


def test_legacy_version_keeps_the_token_of_older_releases():
    raw = hmac.new(settings.app_secret_key.encode(), b"sid1:secretA", hashlib.sha256).hexdigest()
    assert csrf.make_token("sid1", "secretA", 1) == raw
    assert csrf.make_token("sid1", "secretA") != raw  # new sessions: HKDF subkey


def test_validate_checks_the_key_version_of_the_session():
    legacy = csrf.make_token("sid1", "secretA", 1)
    req = _req(origin=settings.app_public_url, header=legacy, cookie=legacy)
    assert csrf.validate(req, "sid1", "secretA", 1) is True
    assert csrf.validate(req, "sid1", "secretA") is False  # a current session rejects it

    current = csrf.make_token("sid1", "secretA")
    req = _req(origin=settings.app_public_url, header=current, cookie=current)
    assert csrf.validate(req, "sid1", "secretA") is True
    assert csrf.validate(req, "sid1", "secretA", 1) is False


def test_csrf_key_is_not_the_totp_key_material(monkeypatch):
    # HMAC (RFC 2104) hashes keys longer than 64 bytes: with the raw master secret as
    # HMAC key, the effective CSRF key was sha256(master), i.e. the legacy TOTP key.
    monkeypatch.setattr(settings, "app_secret_key", "k" * 100)

    def token_under(key: bytes) -> str:
        return hmac.new(key, b"sid1:secretA", hashlib.sha256).hexdigest()

    legacy_totp_key = hashlib.sha256(settings.app_secret_key.encode()).digest()
    assert csrf.make_token("sid1", "secretA", 1) == token_under(legacy_totp_key)  # old overlap
    token = csrf.make_token("sid1", "secretA")
    assert token == token_under(keys.subkey(keys.CSRF_HMAC))
    assert token not in (token_under(legacy_totp_key), token_under(keys.subkey(keys.TOTP_FERNET)))
