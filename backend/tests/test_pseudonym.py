"""Pseudonymous e-mail references: stable for one address (case and blanks
ignored), different per address and per app_secret_key, no address inside."""

from __future__ import annotations

import pytest

from app.config import settings
from app.security.pseudonym import email_ref

pytestmark = pytest.mark.unit


def test_stable_and_normalised():
    ref = email_ref("Person@Example.com ")
    assert ref == email_ref("person@example.com")
    assert len(ref) == 32 and int(ref, 16) >= 0
    assert "person" not in ref


def test_differs_per_address_and_per_secret(monkeypatch):
    ref = email_ref("person@example.com")
    assert ref != email_ref("other@example.com")
    monkeypatch.setattr(settings, "app_secret_key", "another-secret-key-0123456789abcdef")
    assert email_ref("person@example.com") != ref
