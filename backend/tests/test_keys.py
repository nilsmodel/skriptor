"""HKDF subkeys of app_secret_key: one key per purpose, stable labels."""

from __future__ import annotations

import hashlib
import hmac

import pytest

from app.config import settings
from app.security import keys

pytestmark = pytest.mark.unit


def _rfc5869_sha256(ikm: bytes, info: bytes) -> bytes:
    """Independent HKDF-SHA256 (no salt, 32-byte output = one expand block)."""
    prk = hmac.new(b"\0" * 32, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()


def test_subkeys_match_rfc5869_with_fixed_labels():
    # The labels are part of the stored data format (TOTP blobs): pin them.
    master = settings.app_secret_key.encode()
    assert keys.subkey(keys.TOTP_FERNET) == _rfc5869_sha256(master, b"skriptor/totp-fernet/v1")
    assert keys.subkey(keys.CSRF_HMAC) == _rfc5869_sha256(master, b"skriptor/csrf-hmac/v1")


def test_one_key_per_purpose():
    totp_key = keys.subkey(keys.TOTP_FERNET)
    csrf_key = keys.subkey(keys.CSRF_HMAC)
    assert len(totp_key) == len(csrf_key) == 32
    assert totp_key != csrf_key
    master = settings.app_secret_key.encode()
    for key in (totp_key, csrf_key):
        assert key not in (master, hashlib.sha256(master).digest())


def test_subkeys_follow_the_master_secret(monkeypatch):
    before = keys.subkey(keys.CSRF_HMAC)
    assert keys.subkey(keys.CSRF_HMAC) == before
    monkeypatch.setattr(settings, "app_secret_key", "another-master-secret-" + "x" * 32)
    assert keys.subkey(keys.CSRF_HMAC) != before
