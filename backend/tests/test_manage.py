"""Management CLI: create-admin promotes local accounts only, never SSO identities."""

from __future__ import annotations

from sqlalchemy import select

from app.db import SyncSessionLocal
from app.manage import main
from app.models import AppRole, IdentityProvider, User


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
