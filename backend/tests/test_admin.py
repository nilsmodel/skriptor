"""Admin user management: list, PATCH role/disabled, last-admin + self-delete guards."""

from __future__ import annotations

import pytest

from app.models import AppRole, IdentityProvider

pytestmark = pytest.mark.asyncio


async def test_list_users_returns_all(client, create_user, login):
    admin = create_user(role=AppRole.admin)
    create_user(email="alice@example.com")
    create_user(email="bob@example.com")
    await login(client, admin)
    r = await client.get("/api/admin/users")
    assert r.status_code == 200
    assert len(r.json()) == 3


async def test_patch_promote_user_to_admin(client, create_user, login, csrf_headers):
    admin = create_user(role=AppRole.admin)
    target = create_user()
    await login(client, admin)
    r = await client.patch(
        f"/api/admin/users/{target.id}",
        json={"role": "admin"},
        headers=csrf_headers(client),
    )
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "admin"


async def test_patch_disable_user(client, create_user, login, csrf_headers):
    admin = create_user(role=AppRole.admin)
    target = create_user()
    await login(client, admin)
    r = await client.patch(
        f"/api/admin/users/{target.id}",
        json={"disabled": True},
        headers=csrf_headers(client),
    )
    assert r.status_code == 200
    assert r.json()["disabled"] is True


async def test_patch_without_csrf_403(client, create_user, login):
    admin = create_user(role=AppRole.admin)
    target = create_user()
    await login(client, admin)
    r = await client.patch(
        f"/api/admin/users/{target.id}",
        json={"role": "admin"},
        headers={"Origin": "http://testserver"},  # no X-CSRF-Token
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "CSRF-Prüfung fehlgeschlagen"


async def test_cannot_demote_last_active_admin_409(client, create_user, login, csrf_headers):
    # Exactly one admin in the system -> demoting it must be refused.
    admin = create_user(role=AppRole.admin)
    create_user()  # a normal user; does not count as admin
    await login(client, admin)
    r = await client.patch(
        f"/api/admin/users/{admin.id}",
        json={"role": "user"},
        headers=csrf_headers(client),
    )
    assert r.status_code == 409
    assert "letzte aktive Admin" in r.json()["detail"]


async def test_cannot_disable_last_active_admin_409(client, create_user, login, csrf_headers):
    admin = create_user(role=AppRole.admin)
    await login(client, admin)
    r = await client.patch(
        f"/api/admin/users/{admin.id}",
        json={"disabled": True},
        headers=csrf_headers(client),
    )
    assert r.status_code == 409


async def test_demote_admin_allowed_when_another_admin_exists(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    other_admin = create_user(role=AppRole.admin)
    await login(client, admin)
    r = await client.patch(
        f"/api/admin/users/{other_admin.id}",
        json={"role": "user"},
        headers=csrf_headers(client),
    )
    assert r.status_code == 200
    assert r.json()["role"] == "user"


async def test_self_delete_409(client, create_user, login, csrf_headers):
    admin = create_user(role=AppRole.admin)
    create_user(role=AppRole.admin)  # a second admin, so the guard is self-delete, not last-admin
    await login(client, admin)
    r = await client.delete(f"/api/admin/users/{admin.id}", headers=csrf_headers(client))
    assert r.status_code == 409
    assert r.json()["detail"] == "Selbstlöschung nicht erlaubt"


async def test_delete_other_user_204(client, create_user, login, csrf_headers):
    admin = create_user(role=AppRole.admin)
    target = create_user()
    await login(client, admin)
    r = await client.delete(f"/api/admin/users/{target.id}", headers=csrf_headers(client))
    assert r.status_code == 204
    # Confirm removal via the admin listing.
    listing = await client.get("/api/admin/users")
    assert target.email not in {u["email"] for u in listing.json()}


async def test_patch_unknown_user_404(client, create_user, login, csrf_headers):
    admin = create_user(role=AppRole.admin)
    await login(client, admin)
    r = await client.patch(
        "/api/admin/users/11111111-1111-1111-1111-111111111111",
        json={"role": "admin"},
        headers=csrf_headers(client),
    )
    assert r.status_code == 404


async def test_patch_role_of_sso_user_409(client, create_user, login, csrf_headers):
    # SSO roles come from Keycloak on every login; a local change would be reverted.
    admin = create_user(role=AppRole.admin)
    sso = create_user(provider=IdentityProvider.keycloak, password=None)
    await login(client, admin)
    r = await client.patch(
        f"/api/admin/users/{sso.id}",
        json={"role": "admin"},
        headers=csrf_headers(client),
    )
    assert r.status_code == 409
    assert "Keycloak" in r.json()["detail"]


async def test_disable_sso_user_still_allowed(client, create_user, login, csrf_headers):
    admin = create_user(role=AppRole.admin)
    sso = create_user(provider=IdentityProvider.keycloak, password=None)
    await login(client, admin)
    r = await client.patch(
        f"/api/admin/users/{sso.id}",
        json={"disabled": True},
        headers=csrf_headers(client),
    )
    assert r.status_code == 200
    assert r.json()["disabled"] is True
