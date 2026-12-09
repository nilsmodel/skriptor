"""Password policy bounds (app/security/passwords.py): 12 to 128 characters (NIST
800-63B, length only), both limits inclusive, and each violation has its own
message. The numbers are written out here: computed from the module's constants, a
changed policy would pass unnoticed."""

from __future__ import annotations

import pytest

from app.security.passwords import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    validate_password_policy,
)

pytestmark = pytest.mark.unit

TOO_LONG = "Passwort darf höchstens 128 Zeichen lang sein."
TOO_SHORT = "Passwort muss mindestens 12 Zeichen lang sein."


def test_policy_allows_12_to_128_characters():
    assert (MIN_PASSWORD_LENGTH, MAX_PASSWORD_LENGTH) == (12, 128)


def test_overlong_password_is_refused_with_its_own_message():
    assert validate_password_policy("a" * 129) == [TOO_LONG]


def test_both_limits_are_inclusive():
    assert validate_password_policy("a" * 128) == []
    assert validate_password_policy("a" * 12) == []
    assert validate_password_policy("a" * 11) == [TOO_SHORT]
    assert validate_password_policy("") == [TOO_SHORT]
