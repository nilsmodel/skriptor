"""Argon2id hashing + password policy."""

import pytest

from app.security.passwords import (
    MIN_PASSWORD_LENGTH,
    hash_password,
    validate_password_policy,
    verify_password,
)

pytestmark = pytest.mark.unit


def test_hash_verify_roundtrip():
    h = hash_password("correct horse battery staple")
    assert h.startswith("$argon2")
    ok, _ = verify_password("correct horse battery staple", h)
    assert ok is True


def test_wrong_password_fails():
    h = hash_password("s3cret-passphrase-123")
    ok, _ = verify_password("nope", h)
    assert ok is False


def test_verify_none_hash():
    ok, upd = verify_password("whatever", None)
    assert ok is False and upd is None


def test_policy_rejects_short():
    errs = validate_password_policy("a" * (MIN_PASSWORD_LENGTH - 1))
    assert errs


def test_policy_accepts_ok():
    assert validate_password_policy("a" * MIN_PASSWORD_LENGTH) == []
