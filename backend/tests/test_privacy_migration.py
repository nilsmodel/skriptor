"""Migration 0006: SSO display names removed, e-mail addresses in audit rows turned
into references; nothing deleted; the downgrade leaves the data as it is."""

from __future__ import annotations

import importlib.util
import pathlib

import pytest
from alembic.config import Config
from sqlalchemy import select

from alembic import command
from app.db import SyncSessionLocal
from app.models import AuditEvent, IdentityProvider, User
from app.security.pseudonym import email_ref

_ALEMBIC_DIR = pathlib.Path(__file__).resolve().parent.parent / "alembic"


def _alembic(action: str, revision: str) -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(_ALEMBIC_DIR))
    getattr(command, action)(cfg, revision)


def _migration():
    path = _ALEMBIC_DIR / "versions" / "0006_privacy_minimisation.py"
    spec = importlib.util.spec_from_file_location("migration_0006", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.unit
def test_frozen_reference_matches_the_app():
    from app.config import settings

    ref = _migration().email_ref_function(settings.app_secret_key)
    for email in ("alice@example.com", "  Bob@Example.COM "):
        assert ref(email) == email_ref(email)


def _audit_rows() -> dict[str, dict | list | None]:
    with SyncSessionLocal() as db:
        rows = db.execute(select(AuditEvent.event_type, AuditEvent.detail)).all()
    return dict(rows)


def test_upgrade_minimises_existing_data_and_keeps_every_row(create_user):
    sso = create_user(provider=IdentityProvider.keycloak, password=None, display_name="Ada IdP")
    local = create_user(display_name="Administrator")
    with SyncSessionLocal() as db:
        for event_type, detail in [
            ("login_failure", {"email": "Who@Example.com", "reason": "bad_password"}),
            ("login_locked", {"email": "who@example.com"}),
            ("oidc_provisioned", {"email": "sso@example.com", "role": "user"}),
            ("reauth_failure", {"email_ref": "already-a-ref", "action": "x"}),
            ("job_created", {"job_id": "j", "model": "tiny"}),
            ("odd_list", ["email", "x"]),
            ("odd_null", None),
            ("odd_nested", {"email": {"not": "a string"}}),
        ]:
            db.add(AuditEvent(event_type=event_type, detail=detail, source_ip="203.0.113.5"))
        db.commit()

    try:
        _alembic("downgrade", "0005")
    finally:
        _alembic("upgrade", "head")

    with SyncSessionLocal() as db:
        assert db.get(User, sso.id).display_name is None
        assert db.get(User, local.id).display_name == "Administrator"
        n_rows = len(db.execute(select(AuditEvent.id)).all())
        ips = set(db.execute(select(AuditEvent.source_ip)).scalars())
    assert n_rows == 8  # nothing deleted
    assert ips == {"203.0.113.5"}  # other fields untouched
    rows = _audit_rows()
    assert rows["login_failure"] == {
        "email_ref": email_ref("who@example.com"),
        "reason": "bad_password",
    }
    assert rows["login_locked"] == {"email_ref": email_ref("who@example.com")}
    assert rows["oidc_provisioned"] == {"email_ref": email_ref("sso@example.com"), "role": "user"}
    assert rows["reauth_failure"] == {"email_ref": "already-a-ref", "action": "x"}
    assert rows["job_created"] == {"job_id": "j", "model": "tiny"}
    assert rows["odd_list"] == ["email", "x"]
    assert rows["odd_null"] is None
    assert rows["odd_nested"] == {"email": {"not": "a string"}}

    # The downgrade works and restores nothing (it cannot).
    try:
        _alembic("downgrade", "0005")
        assert _audit_rows()["login_locked"] == {"email_ref": email_ref("who@example.com")}
    finally:
        _alembic("upgrade", "head")


def test_conversion_walks_every_row_in_batches(monkeypatch):
    from types import SimpleNamespace

    from sqlalchemy import create_engine

    from app.config import settings

    with SyncSessionLocal() as db:
        for i in range(10):
            db.add(AuditEvent(event_type="login_failure", detail={"email": f"u{i}@example.com"}))
        db.add(AuditEvent(event_type="logout", detail=None))
        db.commit()
    mod = _migration()
    monkeypatch.setattr(mod, "_BATCH", 3)
    engine = create_engine(settings.database_url_sync)
    try:
        with engine.begin() as conn:
            monkeypatch.setattr(mod, "op", SimpleNamespace(get_bind=lambda: conn))
            assert mod._pseudonymise_audit_emails() == 10
    finally:
        engine.dispose()
    with SyncSessionLocal() as db:
        details = db.execute(
            select(AuditEvent.detail).where(AuditEvent.event_type == "login_failure")
        ).scalars()
        refs = {d["email_ref"] for d in details if set(d) == {"email_ref"}}
    assert refs == {email_ref(f"u{i}@example.com") for i in range(10)}
