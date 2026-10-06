"""OIDC JIT provisioning: (issuer, subject) is the key; only verified e-mails count."""

from __future__ import annotations

import pytest

from app.auth.provisioning import AccountConflict, provision_user
from app.db import AsyncSessionLocal

pytestmark = pytest.mark.asyncio

ISSUER = "https://sso.example.com/realms/skriptor"


async def _provision(**overrides):
    kwargs = {
        "issuer": ISSUER,
        "subject": "sub-1",
        "email": None,
        "email_verified": False,
        "display_name": None,
        "roles": [],
    }
    kwargs.update(overrides)
    async with AsyncSessionLocal() as db:
        return await provision_user(db, **kwargs)


# `client` is requested only for its teardown (disposes this loop's async engine).
async def test_unverified_email_gets_placeholder_not_victim_address(client, create_user):
    create_user(email="boss@example.com")
    user = await _provision(email="boss@example.com", email_verified=False)
    assert user.email == "sub-1@sso.local"
    assert user.email_verified is False


async def test_verified_email_clash_with_local_account_is_refused(client, create_user):
    create_user(email="boss@example.com")
    with pytest.raises(AccountConflict):
        await _provision(email="boss@example.com", email_verified=True)


async def test_existing_identity_found_by_subject_ignores_unverified_email(client):
    first = await _provision(email="alice@example.com", email_verified=True)
    again = await _provision(email="mallory@example.com", email_verified=False)
    assert again.id == first.id
    assert again.email == "alice@example.com"


async def test_verified_email_change_is_synced(client):
    await _provision(email="alice@example.com", email_verified=True)
    user = await _provision(email="alice.new@example.com", email_verified=True)
    assert user.email == "alice.new@example.com"
