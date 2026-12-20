"""Admin settings API: retention policy and pilot mode (GET/PUT, activate, reset); the
operator's links have their own module (tests/test_legal_links.py).

Deletion is only ever switched on by an admin's explicit action; RETENTION_LOCKED
makes the environment authoritative but never skips the upgrade preview."""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from app.config import settings
from app.db import SyncSessionLocal
from app.models import AppRole, AuditEvent, RuntimeSettings

pytestmark = pytest.mark.asyncio

URL = "/api/admin/settings"

_POLICY = {
    "mode": "dry_run",
    "media_delete_on_completion": True,
    "media_max_days": 3,
    "transcript_days": 30,
    "job_days": 30,
    "failed_job_days": 7,
    "audit_days": 90,
    "audit_network_days": 30,
    "inactive_account_days": 0,
}


def _set_row(**values) -> None:
    with SyncSessionLocal() as db:
        db.execute(update(RuntimeSettings).where(RuntimeSettings.id == 1).values(**values))
        db.commit()


def _row() -> RuntimeSettings:
    with SyncSessionLocal() as db:
        return db.get(RuntimeSettings, 1)


def _audit(event_type: str) -> list[tuple[object, dict | None]]:
    with SyncSessionLocal() as db:
        rows = db.execute(
            select(AuditEvent.actor_user_id, AuditEvent.detail).where(
                AuditEvent.event_type == event_type
            )
        )
        return [tuple(r) for r in rows]


@pytest_asyncio.fixture
async def admin_client(client, create_user, login):
    admin = create_user(role=AppRole.admin)
    assert (await login(client, admin)).status_code == 200
    client.admin = admin
    return client


# ---- Access -----------------------------------------------------------------------
async def test_requires_login(client):
    assert (await client.get(URL)).status_code == 401


async def test_non_admins_get_403(client, create_user, login, csrf_headers):
    await login(client, create_user())
    assert (await client.get(URL)).status_code == 403
    r = await client.put(URL, json={"pilot_mode": True}, headers=csrf_headers(client))
    assert r.status_code == 403
    for action in ("activate", "reset"):
        r = await client.post(f"{URL}/retention/{action}", headers=csrf_headers(client))
        assert r.status_code == 403
    assert _row().pilot_mode is False


async def test_mutations_require_csrf(admin_client):
    no_token = {"Origin": "http://testserver"}
    r = await admin_client.put(URL, json={"pilot_mode": True}, headers=no_token)
    assert r.status_code == 403
    r = await admin_client.post(f"{URL}/retention/activate", headers=no_token)
    assert r.status_code == 403
    assert _row().pilot_mode is False
    assert _row().retention_mode == "dry_run"


# ---- GET ---------------------------------------------------------------------------
async def test_get_reports_configured_and_effective_values(admin_client):
    r = await admin_client.get(URL)
    assert r.status_code == 200, r.text
    body = r.json()
    ret = body["retention"]
    assert ret["policy"] == _POLICY
    assert ret["env"] == _POLICY
    assert ret["effective_mode"] == "dry_run"
    assert ret["locked"] is False
    assert ret["preview_required"] is False
    assert ret["env_mode_set"] is False
    assert ret["run_requested_at"] is None
    assert body["pilot_mode"] is False
    assert body["pilot_mode_env"] is False
    # The operator's links (tests/test_legal_links.py): none configured in the tests.
    assert (body["privacy_url"], body["imprint_url"]) == ("", "")
    assert (body["privacy_url_env"], body["imprint_url_env"]) == ("", "")
    assert body["legal_links_locked"] is False
    assert body["updated_by"] is None


async def test_get_shows_the_upgrade_preview(admin_client):
    _set_row(retention_mode="on", retention_preview_required=True)
    ret = (await admin_client.get(URL)).json()["retention"]
    assert ret["policy"]["mode"] == "on"
    assert ret["preview_required"] is True
    assert ret["effective_mode"] == "dry_run"


# ---- PUT ---------------------------------------------------------------------------
async def test_put_saves_policy_and_audits_values_only(admin_client, csrf_headers):
    new = {**_POLICY, "transcript_days": 14, "job_days": 21, "audit_days": 180}
    r = await admin_client.put(URL, json={"retention": new}, headers=csrf_headers(admin_client))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["retention"]["policy"] == new
    assert body["updated_by"] == admin_client.admin.id_str
    row = _row()
    assert (row.retention_transcript_days, row.retention_job_days) == (14, 21)
    assert row.updated_by == admin_client.admin.id

    assert _audit("retention_policy_changed") == [
        (
            admin_client.admin.id,
            {
                "action": "update",
                "changed": {
                    "transcript_days": [30, 14],
                    "job_days": [30, 21],
                    "audit_days": [90, 180],
                },
                "activated": False,
            },
        )
    ]


async def test_put_unchanged_policy_writes_no_audit(admin_client, csrf_headers):
    r = await admin_client.put(URL, json={"retention": _POLICY}, headers=csrf_headers(admin_client))
    assert r.status_code == 200, r.text
    assert _audit("retention_policy_changed") == []
    assert _row().updated_by is None


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"transcript_days": 0}, "retention_jobs_outlive_unlimited_transcripts"),
        ({"job_days": 10}, "retention_jobs_shorter_than_transcripts"),
        ({"audit_network_days": 120}, "retention_network_longer_than_audit"),
        ({"inactive_account_days": 7}, "retention_inactive_accounts_too_short"),
        ({"media_max_days": -1}, "greater_than_equal"),
        ({"mode": "aggressive"}, "literal_error"),
    ],
)
async def test_put_rejects_invalid_policies(admin_client, csrf_headers, change, code):
    r = await admin_client.put(
        URL, json={"retention": {**_POLICY, **change}}, headers=csrf_headers(admin_client)
    )
    assert r.status_code == 422
    assert code in {e["type"] for e in r.json()["detail"]}
    assert _row().retention_job_days == 30


async def test_put_rejects_partial_policies_and_unknown_fields(admin_client, csrf_headers):
    partial = {k: v for k, v in _POLICY.items() if k != "audit_days"}
    r = await admin_client.put(URL, json={"retention": partial}, headers=csrf_headers(admin_client))
    assert r.status_code == 422
    r = await admin_client.put(URL, json={"locked": False}, headers=csrf_headers(admin_client))
    assert r.status_code == 422


async def test_put_mode_on_activates_and_ends_the_upgrade_preview(admin_client, csrf_headers):
    _set_row(retention_preview_required=True)
    r = await admin_client.put(
        URL, json={"retention": {**_POLICY, "mode": "on"}}, headers=csrf_headers(admin_client)
    )
    assert r.status_code == 200, r.text
    ret = r.json()["retention"]
    assert (ret["effective_mode"], ret["preview_required"]) == ("on", False)
    detail = _audit("retention_policy_changed")[0][1]
    assert detail["activated"] is True
    assert detail["changed"] == {"mode": ["dry_run", "on"]}


async def test_put_other_changes_keep_the_upgrade_preview(admin_client, csrf_headers):
    _set_row(retention_preview_required=True)
    r = await admin_client.put(
        URL,
        json={"retention": {**_POLICY, "audit_days": 120}},
        headers=csrf_headers(admin_client),
    )
    assert r.status_code == 200
    assert r.json()["retention"]["preview_required"] is True
    assert _row().retention_preview_required is True


async def test_pilot_mode_toggle_is_audited(admin_client, csrf_headers):
    r = await admin_client.put(URL, json={"pilot_mode": True}, headers=csrf_headers(admin_client))
    assert r.status_code == 200, r.text
    assert r.json()["pilot_mode"] is True
    assert _row().pilot_mode is True
    r = await admin_client.put(URL, json={"pilot_mode": False}, headers=csrf_headers(admin_client))
    assert r.json()["pilot_mode"] is False
    assert _audit("pilot_mode_changed") == [
        (admin_client.admin.id, {"enabled": True}),
        (admin_client.admin.id, {"enabled": False}),
    ]
    assert _audit("retention_policy_changed") == []


# ---- RETENTION_LOCKED -------------------------------------------------------------------
@pytest.fixture
def locked(monkeypatch):
    monkeypatch.setattr(settings, "retention_locked", True)


async def test_locked_refuses_retention_changes_but_not_pilot_mode(
    admin_client, csrf_headers, locked
):
    r = await admin_client.put(
        URL, json={"retention": {**_POLICY, "mode": "on"}}, headers=csrf_headers(admin_client)
    )
    assert r.status_code == 409
    assert "RETENTION_LOCKED" in r.json()["detail"]
    r = await admin_client.post(f"{URL}/retention/reset", headers=csrf_headers(admin_client))
    assert r.status_code == 409
    assert _row().retention_mode == "dry_run"

    r = await admin_client.put(URL, json={"pilot_mode": True}, headers=csrf_headers(admin_client))
    assert r.status_code == 200
    assert r.json()["retention"]["locked"] is True


async def test_locked_env_policy_applies(admin_client, locked, monkeypatch):
    monkeypatch.setattr(settings, "retention_mode", "on")
    monkeypatch.setattr(settings, "retention_audit_days", 365)
    ret = (await admin_client.get(URL)).json()["retention"]
    assert ret["policy"]["audit_days"] == 365
    assert ret["policy"]["mode"] == "on"
    assert ret["env_mode_set"] is True
    assert ret["effective_mode"] == "on"  # fresh installation: no preview pending


async def test_locked_upgrade_waits_for_activation(admin_client, csrf_headers, locked, monkeypatch):
    # Upgrade with RETENTION_LOCKED=true and RETENTION_MODE=on: still preview only.
    _set_row(retention_preview_required=True)
    monkeypatch.setattr(settings, "retention_mode", "on")
    ret = (await admin_client.get(URL)).json()["retention"]
    assert (ret["policy"]["mode"], ret["effective_mode"]) == ("on", "dry_run")

    r = await admin_client.post(f"{URL}/retention/activate", headers=csrf_headers(admin_client))
    assert r.status_code == 200, r.text
    ret = r.json()["retention"]
    assert (ret["effective_mode"], ret["preview_required"]) == ("on", False)
    row = _row()
    assert row.retention_preview_required is False
    assert row.retention_mode == "dry_run"  # the stored row is untouched while locked
    assert _audit("retention_policy_changed") == [
        (admin_client.admin.id, {"action": "activate", "changed": {}, "activated": True})
    ]


async def test_locked_activation_needs_env_mode_on(admin_client, csrf_headers, locked):
    _set_row(retention_preview_required=True)
    r = await admin_client.post(f"{URL}/retention/activate", headers=csrf_headers(admin_client))
    assert r.status_code == 409
    assert _row().retention_preview_required is True
    assert (await admin_client.get(URL)).json()["retention"]["effective_mode"] == "dry_run"


# ---- Activate / reset (unlocked) -----------------------------------------------------------
async def test_activate_switches_deletion_on(admin_client, csrf_headers):
    _set_row(retention_preview_required=True)
    r = await admin_client.post(f"{URL}/retention/activate", headers=csrf_headers(admin_client))
    assert r.status_code == 200, r.text
    ret = r.json()["retention"]
    assert (ret["policy"]["mode"], ret["effective_mode"]) == ("on", "on")
    row = _row()
    assert (row.retention_mode, row.retention_preview_required) == ("on", False)
    assert _audit("retention_policy_changed") == [
        (
            admin_client.admin.id,
            {"action": "activate", "changed": {"mode": ["dry_run", "on"]}, "activated": True},
        )
    ]
    # A second activation changes nothing and is not audited again.
    r = await admin_client.post(f"{URL}/retention/activate", headers=csrf_headers(admin_client))
    assert r.status_code == 200
    assert len(_audit("retention_policy_changed")) == 1


async def test_reset_copies_env_values_but_never_switches_deletion_on(
    admin_client, csrf_headers, monkeypatch
):
    _set_row(retention_mode="off", retention_audit_days=400, retention_audit_network_days=7)
    monkeypatch.setattr(settings, "retention_mode", "on")
    r = await admin_client.post(f"{URL}/retention/reset", headers=csrf_headers(admin_client))
    assert r.status_code == 200, r.text
    ret = r.json()["retention"]
    assert ret["policy"] == {**_POLICY, "mode": "dry_run"}
    assert ret["effective_mode"] == "dry_run"
    assert _audit("retention_policy_changed") == [
        (
            admin_client.admin.id,
            {
                "action": "reset",
                "changed": {
                    "mode": ["off", "dry_run"],
                    "audit_days": [400, 90],
                    "audit_network_days": [7, 30],
                },
                "activated": False,
            },
        )
    ]


async def test_reset_keeps_on_and_the_preview_flag(admin_client, csrf_headers, monkeypatch):
    _set_row(retention_mode="on", retention_preview_required=True)
    monkeypatch.setattr(settings, "retention_mode", "on")
    r = await admin_client.post(f"{URL}/retention/reset", headers=csrf_headers(admin_client))
    ret = r.json()["retention"]
    assert ret["policy"]["mode"] == "on"
    assert (ret["preview_required"], ret["effective_mode"]) == (True, "dry_run")
