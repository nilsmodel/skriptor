"""Management CLI: create-admin and reset-totp act on local accounts only, never SSO
identities."""

from __future__ import annotations

from sqlalchemy import select

from app.db import SyncSessionLocal
from app.manage import main
from app.models import AppRole, AuditEvent, IdentityProvider, User
from app.security.totp import encrypt_secret, generate_secret


def _role_of(email: str) -> AppRole:
    with SyncSessionLocal() as db:
        return db.execute(select(User.app_role).where(User.email == email)).scalar_one()


def test_create_admin_refuses_sso_account(create_user, capsys):
    sso = create_user(provider=IdentityProvider.keycloak, password=None)
    assert main(["create-admin", "--email", sso.email]) == 1
    assert _role_of(sso.email) == AppRole.user
    assert "Temporary password" not in capsys.readouterr().out


def test_create_admin_promotes_local_account(create_user):
    local = create_user()
    assert main(["create-admin", "--email", local.email, "--password", "Other-Passw0rd!x"]) == 0
    assert _role_of(local.email) == AppRole.admin


def _totp_state(email: str) -> tuple[bool, bytes | None]:
    with SyncSessionLocal() as db:
        u = db.execute(select(User).where(User.email == email)).scalar_one()
        return u.totp_enabled, u.totp_secret_enc


def _totp_disabled_audit() -> list[tuple[object, dict | None]]:
    with SyncSessionLocal() as db:
        rows = db.execute(
            select(AuditEvent.actor_user_id, AuditEvent.detail).where(
                AuditEvent.event_type == "totp_disabled"
            )
        )
        return [tuple(r) for r in rows]


def test_reset_totp_switches_off_2fa_and_audits(create_user):
    user = create_user(totp_enabled=True, totp_secret_enc=encrypt_secret(generate_secret()))
    assert main(["reset-totp", "--email", f"  {user.email.upper()} "]) == 0
    assert _totp_state(user.email) == (False, None)
    assert _totp_disabled_audit() == [(None, {"target": user.id_str, "via": "cli"})]


def test_reset_totp_refuses_unknown_and_sso_accounts(create_user, capsys):
    assert main(["reset-totp", "--email", "nobody@example.com"]) == 1
    sso = create_user(
        provider=IdentityProvider.keycloak,
        password=None,
        totp_enabled=True,
        totp_secret_enc=encrypt_secret(generate_secret()),
    )
    assert main(["reset-totp", "--email", sso.email]) == 1
    assert "SSO account" in capsys.readouterr().err
    assert _totp_state(sso.email)[0] is True
    assert _totp_disabled_audit() == []


def test_reset_totp_without_2fa_changes_nothing(create_user):
    user = create_user()
    assert main(["reset-totp", "--email", user.email]) == 0
    assert _totp_state(user.email) == (False, None)
    assert _totp_disabled_audit() == []
