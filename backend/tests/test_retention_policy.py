"""Retention policy rules: validation, environment parsing, which policy applies,
and the upgrade preview that neither RETENTION_LOCKED nor a reset can skip."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.models import JobStatus
from app.privacy import policy
from app.privacy.policy import RetentionPolicy

pytestmark = pytest.mark.unit

_BASE = {
    "mode": "on",
    "media_delete_on_completion": True,
    "media_max_days": 3,
    "transcript_days": 30,
    "job_days": 30,
    "failed_job_days": 7,
    "audit_days": 90,
    "audit_network_days": 30,
    "inactive_account_days": 0,
}


def _policy(**overrides) -> RetentionPolicy:
    return RetentionPolicy(**{**_BASE, **overrides})


def _error_type(exc: ValidationError) -> str:
    return exc.errors()[0]["type"]


# ---- Validation rules -------------------------------------------------------
def test_defaults_are_valid_and_zero_means_unlimited():
    assert _policy().transcript_days == 30
    unlimited = _policy(
        media_max_days=0,
        transcript_days=0,
        job_days=0,
        failed_job_days=0,
        audit_days=0,
        audit_network_days=0,
    )
    assert unlimited.job_days == 0


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        # A job delete removes its transcripts: unlimited transcripts need unlimited jobs.
        ({"transcript_days": 0, "job_days": 30}, "retention_jobs_outlive_unlimited_transcripts"),
        ({"transcript_days": 60, "job_days": 30}, "retention_jobs_shorter_than_transcripts"),
        ({"audit_days": 30, "audit_network_days": 60}, "retention_network_longer_than_audit"),
        ({"inactive_account_days": 29}, "retention_inactive_accounts_too_short"),
    ],
)
def test_cross_field_rules(overrides, code):
    with pytest.raises(ValidationError) as exc:
        _policy(**overrides)
    assert _error_type(exc.value) == code


@pytest.mark.parametrize(
    "overrides",
    [
        {"transcript_days": 30, "job_days": 0},  # entries kept, transcripts purged
        {"transcript_days": 30, "job_days": 45},
        {"audit_days": 0, "audit_network_days": 400},  # rows kept forever, IP stripped
        {"audit_days": 90, "audit_network_days": 0},  # IP leaves with the row
        {"inactive_account_days": 30},
    ],
)
def test_allowed_combinations(overrides):
    assert _policy(**overrides)


@pytest.mark.parametrize("days", [-1, policy.MAX_DAYS + 1])
def test_days_out_of_range(days):
    with pytest.raises(ValidationError):
        _policy(media_max_days=days)


def test_unknown_mode_and_extra_fields_are_rejected():
    with pytest.raises(ValidationError):
        _policy(mode="preview")  # the API takes canonical modes only
    with pytest.raises(ValidationError):
        _policy(retention_hold=True)


# ---- Environment -------------------------------------------------------------
def test_unset_mode_means_dry_run():
    s = Settings()
    assert s.retention_mode is None
    assert policy.env_policy(s).mode == "dry_run"
    assert Settings(retention_mode="").retention_mode is None  # compose passes "" when unset


@pytest.mark.parametrize(
    ("raw", "mode"),
    [("on", "on"), (" OFF ", "off"), ("preview", "dry_run"), ("dry_run", "dry_run")],
)
def test_env_mode_aliases(raw, mode):
    assert Settings(retention_mode=raw).retention_mode == mode


def test_env_rejects_unknown_mode(monkeypatch):
    monkeypatch.setenv("RETENTION_MODE", "aggressive")
    with pytest.raises(ValidationError):
        Settings()


def test_env_defaults_match_the_decided_periods():
    p = policy.env_policy(Settings())
    assert (p.media_delete_on_completion, p.media_max_days) == (True, 3)
    assert (p.transcript_days, p.job_days, p.failed_job_days) == (30, 30, 7)
    assert (p.audit_days, p.audit_network_days, p.inactive_account_days) == (90, 30, 0)


def test_contradictory_env_values_stop_every_process(monkeypatch):
    monkeypatch.setenv("RETENTION_TRANSCRIPT_DAYS", "60")
    monkeypatch.setenv("RETENTION_JOB_DAYS", "30")
    with pytest.raises(ValidationError) as exc:
        Settings()
    message = str(exc.value)
    assert "retention_jobs_shorter_than_transcripts" in message
    assert "RETENTION_JOB_DAYS" in message and "RETENTION_TRANSCRIPT_DAYS" in message


def test_env_rejects_negative_days(monkeypatch):
    monkeypatch.setenv("RETENTION_AUDIT_DAYS", "-1")
    with pytest.raises(ValidationError, match="RETENTION_AUDIT_DAYS"):
        Settings()


# ---- Seeding and resolution -----------------------------------------------------
@pytest.mark.parametrize(
    ("env_mode", "has_accounts", "expected"),
    [
        ("on", False, ("on", False)),  # fresh install: what the operator configured
        ("dry_run", False, ("dry_run", False)),
        ("on", True, ("dry_run", True)),  # upgrade: preview first
        ("dry_run", True, ("dry_run", True)),
        ("off", True, ("off", True)),  # never raised by the seed
    ],
)
def test_seed_mode(env_mode, has_accounts, expected):
    assert policy.seed_mode(env_mode, has_accounts=has_accounts) == expected


def test_unlocked_uses_the_stored_policy():
    stored, env = _policy(mode="on", transcript_days=10, job_days=10), _policy(mode="dry_run")
    eff = policy.resolve(stored=stored, env=env, locked=False, preview_required=False)
    assert eff.policy == stored
    assert eff.mode == "on" and eff.deletes


def test_locked_uses_the_environment():
    stored, env = _policy(mode="dry_run"), _policy(mode="on", audit_days=365)
    eff = policy.resolve(stored=stored, env=env, locked=True, preview_required=False)
    assert eff.policy == env
    assert eff.mode == "on"


@pytest.mark.parametrize("locked", [False, True])
def test_upgrade_preview_caps_the_mode_even_when_locked(locked):
    # RETENTION_LOCKED=true with RETENTION_MODE=on on an upgraded installation:
    # nothing is deleted before an admin activates retention.
    eff = policy.resolve(
        stored=_policy(mode="on"), env=_policy(mode="on"), locked=locked, preview_required=True
    )
    assert eff.mode == "dry_run"
    assert eff.counts_only and not eff.deletes


def test_upgrade_preview_keeps_off():
    eff = policy.resolve(
        stored=_policy(mode="off"), env=_policy(mode="on"), locked=False, preview_required=True
    )
    assert eff.mode == "off"


@pytest.mark.parametrize(
    ("current", "env", "expected"),
    [
        ("dry_run", "on", "dry_run"),  # a reset never switches deletion on
        ("off", "on", "dry_run"),
        ("on", "on", "on"),
        ("on", "dry_run", "dry_run"),
        ("on", "off", "off"),
        ("off", "dry_run", "dry_run"),
    ],
)
def test_reset_to_env_never_raises_to_on(current, env, expected):
    new = policy.reset_to_env(_policy(mode=current), _policy(mode=env, audit_days=180))
    assert new.mode == expected
    assert new.audit_days == 180


def test_changes_lists_old_and_new_values():
    old = _policy().model_dump()
    new = _policy(mode="dry_run", audit_days=180)
    assert policy.changes(old, new) == {"mode": ["on", "dry_run"], "audit_days": [90, 180]}


def test_column_mapping_round_trip():
    p = _policy()
    columns = policy.to_columns(p)
    assert set(columns) == {f"retention_{name}" for name in policy.POLICY_FIELDS}

    class Row:
        pass

    row = Row()
    for name, value in columns.items():
        setattr(row, name, value)
    assert RetentionPolicy(**policy.from_columns(row)) == p


# ---- Dates shown to users ------------------------------------------------------------
_END = datetime(2026, 12, 1, 12, tzinfo=UTC)


def _eff(mode="on", **overrides):
    p = _policy(mode=mode, **overrides)
    return policy.resolve(stored=p, env=p, locked=False, preview_required=False)


def test_expiry_dates_for_a_succeeded_job():
    arts, entry = policy.expiry_dates(
        _eff(transcript_days=30, job_days=45),
        status=JobStatus.succeeded,
        finished_at=_END,
        updated_at=_END + timedelta(hours=1),
    )
    assert arts == _END + timedelta(days=30)
    assert entry == _END + timedelta(days=45)


def test_expiry_dates_for_failed_and_canceled_jobs():
    for status in (JobStatus.failed, JobStatus.canceled):
        arts, entry = policy.expiry_dates(_eff(), status=status, finished_at=_END, updated_at=_END)
        assert arts is None
        assert entry == _END + timedelta(days=7)


def test_expiry_dates_fall_back_to_updated_at():
    # Jobs canceled before they started have no finished_at (yet).
    _, entry = policy.expiry_dates(_eff(), status="canceled", finished_at=None, updated_at=_END)
    assert entry == _END + timedelta(days=7)


@pytest.mark.parametrize("mode", ["off", "dry_run"])
def test_no_expiry_dates_unless_on(mode):
    dates = policy.expiry_dates(
        _eff(mode=mode), status="succeeded", finished_at=_END, updated_at=_END
    )
    assert dates == (None, None)


def test_no_expiry_dates_for_unfinished_jobs_or_unlimited_periods():
    for status in ("pending", "queued", "running"):
        assert policy.expiry_dates(_eff(), status=status, finished_at=None, updated_at=_END) == (
            None,
            None,
        )
    unlimited = _eff(transcript_days=0, job_days=0)
    assert policy.expiry_dates(
        unlimited, status="succeeded", finished_at=_END, updated_at=_END
    ) == (None, None)


def test_job_dates_drop_the_results_date_once_purged():
    eff = _eff(transcript_days=30, job_days=45)
    kw = {"status": "succeeded", "finished_at": _END, "updated_at": _END}
    assert policy.job_dates(eff, artifacts_purged_at=None, **kw) == (
        _END + timedelta(days=30),
        _END + timedelta(days=45),
    )
    assert policy.job_dates(eff, artifacts_purged_at=_END + timedelta(days=30), **kw) == (
        None,
        _END + timedelta(days=45),
    )


def test_inactive_deletion_date():
    eff = _eff(inactive_account_days=60)
    kw = {"is_admin": False, "disabled": False, "deletion_pending": False}
    assert policy.inactive_deletion_date(eff, last_activity_at=_END, **kw) == _END + timedelta(
        days=60
    )
    # Never selected by retention: no date.
    for flag in ("is_admin", "disabled", "deletion_pending"):
        assert (
            policy.inactive_deletion_date(eff, last_activity_at=_END, **{**kw, flag: True}) is None
        )
    # Nothing scheduled: period 0, or retention not active.
    assert policy.inactive_deletion_date(_eff(), last_activity_at=_END, **kw) is None
    for mode in ("off", "dry_run"):
        not_on = _eff(mode=mode, inactive_account_days=60)
        assert policy.inactive_deletion_date(not_on, last_activity_at=_END, **kw) is None
    # The upgrade preview caps the mode: no date either.
    p = _policy(inactive_account_days=60)
    pending = policy.resolve(stored=p, env=p, locked=False, preview_required=True)
    assert policy.inactive_deletion_date(pending, last_activity_at=_END, **kw) is None


# ---- Bucket lifecycle backstop ------------------------------------------------------
def test_lifecycle_days_add_a_grace_to_both_buckets():
    days = policy.lifecycle_days(_policy(media_max_days=3, transcript_days=30))
    assert days == {"uploads": 3 + policy.LIFECYCLE_GRACE_DAYS, "transcripts": 37}
    assert policy.lifecycle_days(_policy(media_max_days=0, transcript_days=0, job_days=0)) == {
        "uploads": None,
        "transcripts": None,
    }


def test_lifecycle_uploads_rule_outlasts_unfinished_jobs():
    # The uploads rule waits at least as long as a job can stay unfinished.
    p = _policy(media_max_days=3, transcript_days=30)
    assert policy.lifecycle_days(p, upload_min_days=11)["uploads"] == 11
    assert policy.lifecycle_days(p, upload_min_days=2)["uploads"] == 3 + policy.LIFECYCLE_GRACE_DAYS
    assert policy.lifecycle_days(p, upload_min_days=11)["transcripts"] == 37
    # 0 = keep: no rule, whatever the minimum.
    keep = _policy(media_max_days=0, transcript_days=30)
    assert policy.lifecycle_days(keep, upload_min_days=11)["uploads"] is None


# ---- Deployment wiring --------------------------------------------------------------
def test_compose_passes_every_setting_with_the_code_default():
    import pathlib
    import re

    import yaml

    compose_file = pathlib.Path(__file__).resolve().parents[2] / "docker-compose.yml"
    services = yaml.safe_load(compose_file.read_text())["services"]
    names = [*policy.ENV_NAMES.values(), "RETENTION_LOCKED", "PILOT_MODE"]
    # api, migrate and maintenance share the anchor; the workers merge it into theirs.
    for service in ("api", "migrate", "maintenance", "worker", "worker-gpu"):
        env = services[service]["environment"]
        for name in names:
            match = re.fullmatch(r"\$\{" + name + r":-(.*)\}", env[name])
            assert match, f"{service}: {name}={env[name]!r}"
            default = Settings.model_fields[name.lower()].default
            expected = "" if default is None else str(default)
            assert match.group(1).lower() == expected.lower(), name
