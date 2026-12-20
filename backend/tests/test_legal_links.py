"""The operator's privacy notice and imprint links in the runtime settings
(migration 0008): seeded once from PRIVACY_URL / IMPRINT_URL, changed by admins
through the admin API (validated like the environment, audited), the environment
authoritative while LEGAL_LINKS_LOCKED=true, and served by /api/branding, which
falls back to the environment when the database cannot be read."""

from __future__ import annotations

import pathlib

import pytest
import pytest_asyncio
import yaml
from alembic.config import Config
from sqlalchemy import create_engine, delete, inspect, select, text, update
from sqlalchemy.exc import OperationalError

from alembic import command
from app import meta, runtime_settings
from app.config import LEGAL_LINK_MAX_LENGTH, settings
from app.db import SyncSessionLocal
from app.models import AppRole, AuditEvent, RuntimeSettings
from tests.log_recorder import record_log

URL = "/api/admin/settings"
_ALEMBIC_DIR = pathlib.Path(__file__).resolve().parent.parent / "alembic"
_PRIVACY = "https://example.com/datenschutz"
_IMPRINT = "/impressum.html"


def _alembic(action: str, revision: str) -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(_ALEMBIC_DIR))
    getattr(command, action)(cfg, revision)


def _row() -> RuntimeSettings:
    with SyncSessionLocal() as db:
        return db.get(RuntimeSettings, 1)


def _set_row(**values) -> None:
    with SyncSessionLocal() as db:
        db.execute(update(RuntimeSettings).where(RuntimeSettings.id == 1).values(**values))
        db.commit()


def _audit(event_type: str) -> list[tuple[object, dict | None]]:
    with SyncSessionLocal() as db:
        rows = db.execute(
            select(AuditEvent.actor_user_id, AuditEvent.detail).where(
                AuditEvent.event_type == event_type
            )
        )
        return [tuple(r) for r in rows]


def _columns() -> set[str]:
    engine = create_engine(settings.database_url_sync)
    try:
        return {c["name"] for c in inspect(engine).get_columns("runtime_settings")}
    finally:
        engine.dispose()


@pytest.fixture
def env_links(monkeypatch):
    monkeypatch.setattr(settings, "privacy_url", _PRIVACY)
    monkeypatch.setattr(settings, "imprint_url", _IMPRINT)


@pytest.fixture
def locked(monkeypatch):
    monkeypatch.setattr(settings, "legal_links_locked", True)


@pytest_asyncio.fixture
async def admin_client(client, create_user, login):
    admin = create_user(role=AppRole.admin)
    assert (await login(client, admin)).status_code == 200
    client.admin = admin
    return client


# ---- Compose (unit) --------------------------------------------------------------------
@pytest.mark.unit
def test_only_the_api_gets_the_lock_and_every_process_the_seed_values():
    compose = yaml.safe_load((_ALEMBIC_DIR.parents[1] / "docker-compose.yml").read_text())
    services = compose["services"]
    assert services["api"]["environment"]["LEGAL_LINKS_LOCKED"] == "${LEGAL_LINKS_LOCKED:-false}"
    for name in ("migrate", "maintenance", "worker", "worker-gpu"):
        env = services[name]["environment"]
        assert "LEGAL_LINKS_LOCKED" not in env, name
        # migrate seeds the row from them (0008); every process validates them.
        assert env["PRIVACY_URL"] == "${PRIVACY_URL:-}", name
        assert env["IMPRINT_URL"] == "${IMPRINT_URL:-}", name


# ---- Migration 0008 ------------------------------------------------------------------
def test_migration_0008_seeds_the_existing_row_from_the_environment(monkeypatch):
    _set_row(pilot_mode=True, retention_audit_days=180)
    try:
        _alembic("downgrade", "0007")
        assert not {"privacy_url", "imprint_url"} & _columns()
        # The operator's .env as it was before the update.
        monkeypatch.setattr(settings, "privacy_url", _PRIVACY)
        monkeypatch.setattr(settings, "imprint_url", _IMPRINT)
    finally:
        _alembic("upgrade", "head")
    row = _row()
    assert (row.privacy_url, row.imprint_url) == (_PRIVACY, _IMPRINT)
    # Additive: the rest of the row is untouched.
    assert (row.pilot_mode, row.retention_audit_days) == (True, 180)

    # Downgrade and upgrade again: the columns go, and come back seeded once more.
    try:
        _alembic("downgrade", "0007")
        assert not {"privacy_url", "imprint_url"} & _columns()
        monkeypatch.setattr(settings, "privacy_url", "")
    finally:
        _alembic("upgrade", "head")
    row = _row()
    assert (row.privacy_url, row.imprint_url) == ("", _IMPRINT)


def test_migration_0008_without_a_row_leaves_the_seed_to_the_app(env_links):
    try:
        _alembic("downgrade", "0007")
        engine = create_engine(settings.database_url_sync)
        try:
            with engine.begin() as conn:
                conn.execute(text("DELETE FROM runtime_settings"))
        finally:
            engine.dispose()
    finally:
        _alembic("upgrade", "head")
    with SyncSessionLocal() as db:
        assert db.get(RuntimeSettings, 1) is None
        row = runtime_settings.get_row_sync(db)
        assert (row.privacy_url, row.imprint_url) == (_PRIVACY, _IMPRINT)


def test_the_previous_release_can_seed_a_row_without_the_links():
    # 0.3.0 knows neither column: its seed INSERT names only its own, and the
    # server default fills the links in (no link).
    with SyncSessionLocal() as db:
        db.execute(delete(RuntimeSettings))
        db.commit()
    engine = create_engine(settings.database_url_sync)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO runtime_settings (id, retention_mode, "
                    "retention_media_delete_on_completion, retention_media_max_days, "
                    "retention_transcript_days, retention_job_days, retention_failed_job_days, "
                    "retention_audit_days, retention_audit_network_days, "
                    "retention_inactive_account_days, retention_preview_required, pilot_mode) "
                    "VALUES (1, 'dry_run', true, 3, 30, 30, 7, 90, 30, 0, false, false)"
                )
            )
    finally:
        engine.dispose()
    row = _row()
    assert (row.privacy_url, row.imprint_url) == ("", "")


def test_the_database_refuses_links_longer_than_the_limit():
    from sqlalchemy.exc import DBAPIError

    with pytest.raises(DBAPIError):
        _set_row(privacy_url="/" + "a" * LEGAL_LINK_MAX_LENGTH)
    assert _row().privacy_url == ""


def test_a_missing_row_is_seeded_with_the_environment_links(env_links):
    with SyncSessionLocal() as db:
        db.execute(delete(RuntimeSettings))
        db.commit()
        row = runtime_settings.get_row_sync(db)
        assert (row.privacy_url, row.imprint_url) == (_PRIVACY, _IMPRINT)


def test_later_environment_changes_do_not_reach_the_row(monkeypatch):
    _set_row(privacy_url=_PRIVACY)
    monkeypatch.setattr(settings, "privacy_url", "https://example.org/new")
    with SyncSessionLocal() as db:
        row = runtime_settings.get_row_sync(db)
        assert row.privacy_url == _PRIVACY
        assert runtime_settings.effective_legal_links(row).privacy_url == _PRIVACY


# ---- Access ----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_anonymous_requests_get_401(client, csrf_headers):
    assert (await client.get(URL)).status_code == 401
    r = await client.put(URL, json={"privacy_url": _PRIVACY}, headers=csrf_headers(client))
    assert r.status_code == 401
    assert _row().privacy_url == ""


@pytest.mark.asyncio
async def test_non_admins_get_403(client, create_user, login, csrf_headers):
    await login(client, create_user())
    assert (await client.get(URL)).status_code == 403
    r = await client.put(URL, json={"privacy_url": _PRIVACY}, headers=csrf_headers(client))
    assert r.status_code == 403
    assert _row().privacy_url == ""
    assert _audit("legal_links_changed") == []


@pytest.mark.asyncio
async def test_changes_require_csrf(admin_client):
    r = await admin_client.put(
        URL, json={"privacy_url": _PRIVACY}, headers={"Origin": "http://testserver"}
    )
    assert r.status_code == 403
    assert _row().privacy_url == ""


# ---- GET / PUT -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_get_reports_the_stored_links_and_the_environment(admin_client, monkeypatch):
    _set_row(privacy_url=_PRIVACY, imprint_url=_IMPRINT)
    monkeypatch.setattr(settings, "imprint_url", "/impressum-alt.html")
    body = (await admin_client.get(URL)).json()
    assert body["privacy_url"] == _PRIVACY
    assert body["imprint_url"] == _IMPRINT
    assert body["privacy_url_env"] == ""
    assert body["imprint_url_env"] == "/impressum-alt.html"
    assert body["legal_links_locked"] is False


@pytest.mark.asyncio
async def test_put_saves_the_links_and_audits_old_and_new_values(admin_client, csrf_headers):
    r = await admin_client.put(
        URL,
        json={"privacy_url": f"  {_PRIVACY}  ", "imprint_url": _IMPRINT},
        headers=csrf_headers(admin_client),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["privacy_url"], body["imprint_url"]) == (_PRIVACY, _IMPRINT)  # trimmed
    assert body["updated_by"] == admin_client.admin.id_str
    row = _row()
    assert (row.privacy_url, row.imprint_url) == (_PRIVACY, _IMPRINT)
    assert row.updated_by == admin_client.admin.id
    assert _audit("legal_links_changed") == [
        (
            admin_client.admin.id,
            {"changed": {"privacy_url": ["", _PRIVACY], "imprint_url": ["", _IMPRINT]}},
        )
    ]
    # Nothing else was changed or audited.
    assert _audit("retention_policy_changed") == []
    assert _audit("pilot_mode_changed") == []
    assert row.pilot_mode is False


@pytest.mark.asyncio
async def test_only_changed_links_are_audited(admin_client, csrf_headers):
    _set_row(privacy_url=_PRIVACY, imprint_url=_IMPRINT)
    r = await admin_client.put(
        URL,
        json={"privacy_url": _PRIVACY, "imprint_url": "https://example.com/impressum"},
        headers=csrf_headers(admin_client),
    )
    assert r.status_code == 200, r.text
    assert _audit("legal_links_changed") == [
        (
            admin_client.admin.id,
            {"changed": {"imprint_url": [_IMPRINT, "https://example.com/impressum"]}},
        )
    ]


@pytest.mark.asyncio
async def test_unchanged_or_omitted_links_write_no_audit(admin_client, csrf_headers):
    _set_row(privacy_url=_PRIVACY)
    for payload in ({"privacy_url": _PRIVACY}, {"privacy_url": None}, {"pilot_mode": False}):
        r = await admin_client.put(URL, json=payload, headers=csrf_headers(admin_client))
        assert r.status_code == 200, r.text
        assert r.json()["privacy_url"] == _PRIVACY
    assert _audit("legal_links_changed") == []
    assert _row().updated_by is None


@pytest.mark.asyncio
async def test_an_empty_value_removes_the_link(admin_client, csrf_headers):
    _set_row(privacy_url=_PRIVACY, imprint_url=_IMPRINT)
    r = await admin_client.put(URL, json={"imprint_url": "   "}, headers=csrf_headers(admin_client))
    assert r.status_code == 200, r.text
    assert (r.json()["privacy_url"], r.json()["imprint_url"]) == (_PRIVACY, "")
    assert _row().imprint_url == ""
    assert _audit("legal_links_changed")[0][1] == {"changed": {"imprint_url": [_IMPRINT, ""]}}


@pytest.mark.asyncio
async def test_links_and_pilot_mode_change_in_one_request(admin_client, csrf_headers):
    r = await admin_client.put(
        URL, json={"pilot_mode": True, "privacy_url": _PRIVACY}, headers=csrf_headers(admin_client)
    )
    assert r.status_code == 200, r.text
    assert (r.json()["pilot_mode"], r.json()["privacy_url"]) == (True, _PRIVACY)
    assert len(_audit("pilot_mode_changed")) == 1
    assert len(_audit("legal_links_changed")) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("javascript:alert(1)", "legal_link_invalid"),
        ("data:text/html,hi", "legal_link_invalid"),
        ("//evil.example/x", "legal_link_invalid"),
        ("/\\evil.example", "legal_link_invalid"),
        ("https://example.com/a b", "legal_link_invalid"),
        ("https://example.com/\tx", "legal_link_invalid"),
        ("ftp://example.com/x", "legal_link_invalid"),
        ("https://", "legal_link_invalid"),
        ("example.com/datenschutz", "legal_link_invalid"),
        ("/" + "a" * LEGAL_LINK_MAX_LENGTH, "legal_link_too_long"),
    ],
)
async def test_put_rejects_unsafe_or_too_long_links(admin_client, csrf_headers, value, code):
    _set_row(privacy_url=_PRIVACY)
    for field in ("privacy_url", "imprint_url"):
        r = await admin_client.put(URL, json={field: value}, headers=csrf_headers(admin_client))
        assert r.status_code == 422, r.text
        [error] = r.json()["detail"]
        assert error["type"] == code
        assert error["loc"] == ["body", field]
        # A German message naming the link, without the submitted value.
        assert error["msg"].startswith("Der Link zu")
        assert value not in error["msg"]
    row = _row()
    assert (row.privacy_url, row.imprint_url) == (_PRIVACY, "")
    assert _audit("legal_links_changed") == []


@pytest.mark.asyncio
async def test_the_longest_allowed_link_is_saved(admin_client, csrf_headers):
    longest = "/" + "a" * (LEGAL_LINK_MAX_LENGTH - 1)
    r = await admin_client.put(
        URL, json={"privacy_url": longest}, headers=csrf_headers(admin_client)
    )
    assert r.status_code == 200, r.text
    assert _row().privacy_url == longest


@pytest.mark.asyncio
async def test_put_rejects_links_that_are_no_strings(admin_client, csrf_headers):
    r = await admin_client.put(URL, json={"privacy_url": 42}, headers=csrf_headers(admin_client))
    assert r.status_code == 422


# ---- LEGAL_LINKS_LOCKED ----------------------------------------------------------------
@pytest.mark.asyncio
async def test_locked_refuses_changes_and_reports_the_environment(
    admin_client, csrf_headers, env_links, locked
):
    _set_row(privacy_url="https://example.org/stored")
    body = (await admin_client.get(URL)).json()
    assert body["legal_links_locked"] is True
    assert (body["privacy_url"], body["imprint_url"]) == (_PRIVACY, _IMPRINT)
    assert (body["privacy_url_env"], body["imprint_url_env"]) == (_PRIVACY, _IMPRINT)

    for payload in ({"privacy_url": "/neu.html"}, {"imprint_url": ""}, {"privacy_url": _PRIVACY}):
        r = await admin_client.put(URL, json=payload, headers=csrf_headers(admin_client))
        assert r.status_code == 409
        assert "LEGAL_LINKS_LOCKED" in r.json()["detail"]
    assert _row().privacy_url == "https://example.org/stored"  # untouched
    assert _audit("legal_links_changed") == []

    # Other settings can still be changed.
    r = await admin_client.put(URL, json={"pilot_mode": True}, headers=csrf_headers(admin_client))
    assert r.status_code == 200
    assert r.json()["privacy_url"] == _PRIVACY


@pytest.mark.asyncio
async def test_locked_branding_serves_the_environment_without_the_database(
    client, env_links, locked, monkeypatch
):
    _set_row(privacy_url="https://example.org/stored", imprint_url="/stored.html")
    reads: list[object] = []

    # Counted rather than raised: the endpoint's fallback would swallow an error
    # and serve the same environment values, hiding a read.
    async def counting_read(*args, **kwargs):
        reads.append(args)
        raise OperationalError("SELECT", {}, ConnectionRefusedError())

    monkeypatch.setattr(runtime_settings, "get_row", counting_read)
    logged = record_log(monkeypatch, meta)
    body = (await client.get("/api/branding")).json()
    assert (body["privacy_url"], body["imprint_url"]) == (_PRIVACY, _IMPRINT)
    assert reads == []
    assert logged.calls == []  # no fallback either: the database was never asked


# ---- /api/branding ---------------------------------------------------------------------
@pytest.mark.asyncio
async def test_branding_serves_the_stored_links(client, monkeypatch):
    _set_row(privacy_url=_PRIVACY, imprint_url=_IMPRINT)
    monkeypatch.setattr(settings, "privacy_url", "https://example.org/env")
    r = await client.get("/api/branding")
    assert r.status_code == 200
    body = r.json()
    assert (body["privacy_url"], body["imprint_url"]) == (_PRIVACY, _IMPRINT)


@pytest.mark.asyncio
async def test_branding_falls_back_to_the_environment_when_the_database_fails(
    client, env_links, monkeypatch
):
    _set_row(privacy_url="https://example.org/stored")

    async def broken(*_args, **_kwargs):
        raise OperationalError("SELECT secret-value", {}, ConnectionRefusedError())

    monkeypatch.setattr(runtime_settings, "get_row", broken)
    logged = record_log(monkeypatch, meta)
    r = await client.get("/api/branding")
    assert r.status_code == 200
    body = r.json()
    assert (body["privacy_url"], body["imprint_url"]) == (_PRIVACY, _IMPRINT)
    assert body["name"] == settings.brand_name  # the rest of the branding as usual
    # Logged with the error's type only, never its text.
    assert logged.calls == [("warning", "legal_links_unavailable", {"error": "OperationalError"})]


@pytest.mark.asyncio
async def test_a_saved_link_reaches_the_branding_at_once(admin_client, csrf_headers):
    r = await admin_client.put(
        URL, json={"privacy_url": _PRIVACY}, headers=csrf_headers(admin_client)
    )
    assert r.status_code == 200
    assert (await admin_client.get("/api/branding")).json()["privacy_url"] == _PRIVACY
