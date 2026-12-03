"""LOCAL_LOGIN_ENABLED: SSO-only operation without locking anybody out."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.config import Settings, settings
from app.db import SyncSessionLocal
from app.manage import main
from app.models import AppRole, IdentityProvider, User

ORIGIN = "http://testserver"
SID_COOKIE = "__Host-sid"


@pytest.fixture
def sso_only(monkeypatch):
    """OIDC on, local password login switched off (restored after the test)."""
    monkeypatch.setattr(settings, "oidc_enabled", True)
    monkeypatch.setattr(settings, "local_login_enabled", False)


# ---- Pure config logic ---------------------------------------------------
@pytest.mark.unit
def test_local_login_active_defaults_on_and_is_fail_safe_without_oidc():
    assert Settings().local_login_active is True
    assert Settings(oidc_enabled=True).local_login_active is True
    assert Settings(oidc_enabled=True, local_login_enabled=False).local_login_active is False
    # Without OIDC, switching local login off would lock everybody out -> stays on.
    assert Settings(oidc_enabled=False, local_login_enabled=False).local_login_active is True


@pytest.mark.unit
def test_local_login_enabled_parses_env(monkeypatch):
    monkeypatch.setenv("OIDC_ENABLED", "true")
    monkeypatch.setenv("LOCAL_LOGIN_ENABLED", "false")
    assert Settings().local_login_active is False


# ---- API -------------------------------------------------------------------
@pytest.mark.asyncio
async def test_auth_config_reports_local_login_on_by_default(client):
    r = await client.get("/api/auth/config")
    assert r.status_code == 200
    assert r.json()["local_login_enabled"] is True


@pytest.mark.asyncio
async def test_login_refused_in_sso_only_mode(client, create_user, sso_only):
    user = create_user()
    r = await client.post(
        "/api/auth/login",
        json={"email": user.email, "password": user.password},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "Lokale Anmeldung ist deaktiviert"
    assert not client.cookies.get(SID_COOKIE)
    assert (await client.get("/api/auth/config")).json()["local_login_enabled"] is False


@pytest.mark.asyncio
async def test_login_stays_on_without_oidc(client, create_user, login, monkeypatch):
    monkeypatch.setattr(settings, "oidc_enabled", False)
    monkeypatch.setattr(settings, "local_login_enabled", False)
    assert (await client.get("/api/auth/config")).json()["local_login_enabled"] is True
    assert (await login(client, create_user())).status_code == 200
    assert (await client.get("/api/auth/me")).status_code == 200


@pytest.mark.asyncio
async def test_open_password_session_ends_when_switched_off(
    client, create_user, login, monkeypatch
):
    assert (await login(client, create_user())).status_code == 200
    assert (await client.get("/api/auth/me")).status_code == 200

    monkeypatch.setattr(settings, "oidc_enabled", True)
    monkeypatch.setattr(settings, "local_login_enabled", False)
    assert (await client.get("/api/auth/me")).status_code == 401

    # The session is destroyed server-side, not just refused: switching back
    # does not revive it.
    monkeypatch.setattr(settings, "local_login_enabled", True)
    assert (await client.get("/api/auth/me")).status_code == 401


# ---- Bootstrap / CLI keep working as documented ---------------------------
@pytest.mark.asyncio
async def test_bootstrap_admin_still_created_in_sso_only_mode(client, sso_only, monkeypatch):
    from app.auth.bootstrap import bootstrap_admin

    monkeypatch.setattr(settings, "bootstrap_admin_email", "Boot@Example.com")
    monkeypatch.setattr(settings, "bootstrap_admin_password", "Boot-Passw0rd!x-long")
    await bootstrap_admin()
    with SyncSessionLocal() as db:
        user = db.execute(select(User)).scalar_one()
    assert user.email == "boot@example.com"
    assert user.app_role == AppRole.admin
    assert user.identity_provider == IdentityProvider.local
    assert user.must_change_password is True


def test_create_admin_works_and_hints_in_sso_only_mode(sso_only, capsys):
    assert main(["create-admin", "--email", "breakglass@example.com"]) == 0
    out = capsys.readouterr().out
    assert "Temporary password" in out
    assert "LOCAL_LOGIN_ENABLED=true" in out
    with SyncSessionLocal() as db:
        user = db.execute(select(User).where(User.email == "breakglass@example.com")).scalar_one()
    assert user.app_role == AppRole.admin


def test_create_admin_prints_no_hint_by_default(capsys):
    assert main(["create-admin", "--email", "admin2@example.com"]) == 0
    assert "LOCAL_LOGIN_ENABLED" not in capsys.readouterr().out
