"""OIDC JIT provisioning: (issuer, subject) is the key; only verified e-mails count.
Data minimisation (D16): no display name; sign-ins stamp login and activity;
the account's creation is audited without its address."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.auth.provisioning import AccountConflict, provision_user
from app.db import AsyncSessionLocal, SyncSessionLocal
from app.models import AuditEvent, IdentityProvider, User
from app.security.pseudonym import email_ref

pytestmark = pytest.mark.asyncio

ISSUER = "https://sso.example.com/realms/skriptor"


async def _provision(**overrides):
    kwargs = {
        "issuer": ISSUER,
        "subject": "sub-1",
        "email": None,
        "email_verified": False,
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
    # The IdP no longer confirms the kept address.
    assert again.email_verified is False


async def test_verified_email_change_is_synced(client):
    await _provision(email="alice@example.com", email_verified=True)
    user = await _provision(email="alice.new@example.com", email_verified=True)
    assert user.email == "alice.new@example.com"
    assert user.email_verified is True


def _row(user_id) -> User:
    with SyncSessionLocal() as db:
        return db.get(User, user_id)


def _audit() -> list[tuple[str, object, dict | None]]:
    with SyncSessionLocal() as db:
        rows = db.execute(
            select(AuditEvent.event_type, AuditEvent.actor_user_id, AuditEvent.detail).order_by(
                AuditEvent.ts
            )
        ).all()
    return [tuple(r) for r in rows]


async def test_display_name_is_not_taken_from_the_idp(client):
    with pytest.raises(TypeError):
        await _provision(display_name="Alice Example")  # no such parameter any more
    user = await _provision(email="alice@example.com", email_verified=True)
    assert _row(user.id).display_name is None


async def test_display_name_stored_by_an_earlier_version_goes_at_the_next_sign_in(client):
    user = await _provision(email="alice@example.com", email_verified=True)
    with SyncSessionLocal() as db:
        db.get(User, user.id).display_name = "Alice Example"
        db.commit()
    await _provision(email="alice@example.com", email_verified=True)
    assert _row(user.id).display_name is None


async def test_every_sso_sign_in_stamps_login_and_activity(client):
    user = await _provision(email="alice@example.com", email_verified=True)
    first = _row(user.id)
    assert first.last_login_at is not None
    assert first.last_activity_at == first.last_login_at
    long_ago = datetime.now(UTC) - timedelta(days=400)
    with SyncSessionLocal() as db:
        row = db.get(User, user.id)
        row.last_login_at = row.last_activity_at = long_ago
        db.commit()
    await _provision(email="alice@example.com", email_verified=True)
    again = _row(user.id)
    assert again.last_activity_at > long_ago + timedelta(days=399)
    assert again.last_login_at == again.last_activity_at


async def test_new_sso_account_is_audited_without_its_address(client):
    user = await _provision(email="alice@example.com", email_verified=True)
    assert _row(user.id).identity_provider == IdentityProvider.keycloak
    events = _audit()
    assert (
        "oidc_provisioned",
        user.id,
        {"email_ref": email_ref("alice@example.com"), "role": "user"},
    ) in events
    assert (
        "user_created",
        user.id,
        {"target": str(user.id), "via": "oidc", "role": "user"},
    ) in events
    assert "alice@example.com" not in repr(events)
    # A second sign-in creates nothing.
    await _provision(email="alice@example.com", email_verified=True)
    assert [e for e, _, _ in _audit()].count("user_created") == 1


# email_verified describes the STORED address, so a mail gate on the flag never passes
# for an address the IdP does not currently confirm for this identity.
async def test_placeholder_is_never_verified(client):
    # Verified claim but no address: the account gets the placeholder.
    user = await _provision(email=None, email_verified=True)
    assert user.email == "sub-1@sso.local"
    assert user.email_verified is False
    again = await _provision(email=None, email_verified=True)
    assert again.id == user.id
    assert again.email_verified is False


async def test_kept_address_is_unverified_while_the_new_one_is_taken(client, create_user):
    create_user(email="boss@example.com")
    first = await _provision(email="alice@example.com", email_verified=True)
    assert first.email_verified is True

    again = await _provision(email="boss@example.com", email_verified=True)
    assert again.id == first.id
    assert again.email == "alice@example.com"
    assert again.email_verified is False

    # Once the IdP confirms the stored address again, it counts as verified again.
    back = await _provision(email="Alice@Example.com", email_verified=True)
    assert back.email == "alice@example.com"
    assert back.email_verified is True
