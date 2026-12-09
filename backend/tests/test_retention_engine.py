"""Retention engine (app/privacy/retention.py) against real Postgres and Redis with
the in-memory MinIO fake: each step, the modes (on deletes, dry_run counts, off
skips), the steps that run in every mode (stale jobs, erasures, orphans,
lifecycle), the upgrade preview that RETENTION_LOCKED cannot bypass, storage
errors that keep rows, idempotency, the advisory lock, the time budget, the run
log, and the CLI."""

from __future__ import annotations

import json
import pathlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, func, select, text

from alembic import command
from app.audit import RETENTION_RUN
from app.config import settings
from app.db import SyncSessionLocal
from app.manage import main as manage
from app.models import (
    AppRole,
    AuditEvent,
    Job,
    JobStatus,
    RetentionRun,
    RuntimeSettings,
    TranscriptArtifact,
    User,
)
from app.privacy import erasure, policy, retention

UPLOADS = settings.minio_bucket_uploads
TRANSCRIPTS = settings.minio_bucket_transcripts
NOW = datetime.now(UTC)
DAY = timedelta(days=1)


# ---- helpers ------------------------------------------------------------------------
def _settings(*, preview_required: bool | None = None, **retention_values) -> None:
    with SyncSessionLocal() as db:
        row = db.get(RuntimeSettings, 1)
        for name, value in retention_values.items():
            setattr(row, f"retention_{name}", value)
        if preview_required is not None:
            row.retention_preview_required = preview_required
        db.commit()


def _job(job_id) -> Job | None:
    with SyncSessionLocal() as db:
        return db.get(Job, job_id)


def _set_job(job_id, **fields) -> None:
    with SyncSessionLocal() as db:
        job = db.get(Job, job_id)
        for k, v in fields.items():
            setattr(job, k, v)
        db.commit()


def _user(user_id) -> User | None:
    with SyncSessionLocal() as db:
        return db.get(User, user_id)


def _artifacts(job_id) -> list[TranscriptArtifact]:
    with SyncSessionLocal() as db:
        return list(
            db.execute(
                select(TranscriptArtifact).where(TranscriptArtifact.job_id == job_id)
            ).scalars()
        )


def _audit(event_type: str | None = None) -> list[AuditEvent]:
    with SyncSessionLocal() as db:
        stmt = select(AuditEvent).order_by(AuditEvent.ts)
        if event_type:
            stmt = stmt.where(AuditEvent.event_type == event_type)
        return list(db.execute(stmt).scalars())


def _runs() -> list[RetentionRun]:
    with SyncSessionLocal() as db:
        return list(db.execute(select(RetentionRun).order_by(RetentionRun.started_at)).scalars())


def _finished_job(create_job, fake_minio, user, *, days_ago: float, status=JobStatus.succeeded):
    """A finished job with its source media and (when succeeded) a transcript."""
    end = NOW - timedelta(days=days_ago)
    artifacts = None
    job_id = uuid.uuid4()
    if status == JobStatus.succeeded:
        artifacts = [("txt", f"transcripts/{user.id}/{job_id}/result.txt", 1234)]
    job = create_job(
        user,
        status=status,
        original_filename="secret-meeting.wav",
        created_at=end - timedelta(hours=1),
        finished_at=end,
        artifacts=artifacts,
    )
    if artifacts:
        # The fixture picked the id; move the artifact under the real job id.
        key = f"transcripts/{user.id}/{job.id}/result.txt"
        with SyncSessionLocal() as db:
            art = db.execute(
                select(TranscriptArtifact).where(TranscriptArtifact.job_id == job.id)
            ).scalar_one()
            art.object_key = key
            db.commit()
        fake_minio.put_object(TRANSCRIPTS, key, b"transcript")
    fake_minio.put_object(UPLOADS, job.input_key, b"audio")
    return job


def _run(**kwargs) -> retention.RunResult:
    result = retention.run_retention(trigger="cli", **kwargs)
    assert result is not None
    return result


# ---- mode "on": each time-based step ------------------------------------------------------
def test_mode_on_deletes_what_is_due_and_keeps_the_rest(create_user, create_job, fake_minio):
    _settings(mode="on")
    user = create_user()
    old = _finished_job(create_job, fake_minio, user, days_ago=31)
    recent = _finished_job(create_job, fake_minio, user, days_ago=5)
    old_failed = _finished_job(create_job, fake_minio, user, days_ago=8, status=JobStatus.failed)
    new_failed = _finished_job(create_job, fake_minio, user, days_ago=2, status=JobStatus.failed)

    result = _run()

    # Succeeded > 30 days and failed > 7 days: entry and every object gone.
    assert _job(old.id) is None and _job(old_failed.id) is None
    assert fake_minio.keys(TRANSCRIPTS, f"transcripts/{user.id}/{old.id}/") == []
    assert fake_minio.keys(UPLOADS, old.input_key) == []
    assert fake_minio.keys(UPLOADS, old_failed.input_key) == []
    # Younger jobs stay with their transcripts; only their source media went
    # (deleted on completion).
    kept = _job(recent.id)
    assert kept is not None and kept.media_purged_at is not None
    assert kept.artifacts_purged_at is None and kept.original_filename == "secret-meeting.wav"
    assert fake_minio.keys(TRANSCRIPTS, f"transcripts/{user.id}/{recent.id}/")
    assert fake_minio.keys(UPLOADS, recent.input_key) == []
    assert _job(new_failed.id).media_purged_at is not None

    c = result.counts
    assert (c["job_records"], c["failed_job_records"]) == (1, 1)
    assert c["transcripts"] == 1  # the old job's, before its entry went
    assert c["media"] == 4
    assert result.mode == "on" and result.errors == 0 and c["preview"] == []
    (event,) = _audit(RETENTION_RUN)
    assert event.actor_user_id is None and event.source_ip is None
    assert event.detail["job_records"] == 1 and event.detail["mode"] == "on"


def test_transcripts_go_before_the_entry_and_take_the_filename(create_user, create_job, fake_minio):
    _settings(mode="on", transcript_days=10, job_days=30)
    user = create_user()
    job = _finished_job(create_job, fake_minio, user, days_ago=15)

    result = _run()

    row = _job(job.id)
    assert row is not None  # the entry stays until job_days
    assert row.artifacts_purged_at is not None
    assert row.original_filename is None and row.output_keys is None  # decision D6
    assert _artifacts(job.id) == []
    assert fake_minio.keys(TRANSCRIPTS, f"transcripts/{user.id}/{job.id}/") == []
    assert result.counts["transcripts"] == 1
    assert result.counts["transcript_bytes"] == 1234
    # Retention bookkeeping does not move the job's own time stamps.
    assert row.finished_at == _job(job.id).finished_at


def test_second_run_finds_nothing_left(create_user, create_job, fake_minio):
    _settings(mode="on")
    user = create_user()
    _finished_job(create_job, fake_minio, user, days_ago=40)
    _finished_job(create_job, fake_minio, user, days_ago=9, status=JobStatus.canceled)
    first = _run()
    assert first.counts["job_records"] + first.counts["failed_job_records"] == 2

    second = _run()
    assert second.counts["changed"] == 0 and second.errors == 0
    assert len(_audit(RETENTION_RUN)) == 1  # a run that changed nothing is not audited


def test_canceled_job_without_end_time_counts_from_its_last_update(
    create_user, create_job, fake_minio
):
    # Jobs canceled before they started may lack finished_at.
    _settings(mode="on")
    user = create_user()
    old = create_job(user, status=JobStatus.canceled, updated_at=NOW - 8 * DAY)
    new = create_job(user, status=JobStatus.canceled, updated_at=NOW - 2 * DAY)

    _run()

    assert _job(old.id) is None
    assert _job(new.id) is not None


def test_unfinished_jobs_and_their_objects_are_never_touched(create_user, create_job, fake_minio):
    _settings(mode="on", media_max_days=1)
    user = create_user()
    queued = create_job(user, status=JobStatus.queued, created_at=NOW - 2 * DAY)
    running = create_job(user, status=JobStatus.running, created_at=NOW - 2 * DAY)
    _set_job(running.id, started_at=NOW - timedelta(minutes=5))
    for job in (queued, running):
        fake_minio.put_object(UPLOADS, job.input_key, mtime=NOW - 2 * DAY)

    result = _run()

    assert _job(queued.id).status == JobStatus.queued
    assert _job(running.id).status == JobStatus.running
    assert fake_minio.keys(UPLOADS, queued.input_key) == [queued.input_key]
    assert fake_minio.keys(UPLOADS, running.input_key) == [running.input_key]
    assert result.counts["media"] == 0 and result.counts["stale_jobs"] == 0


def test_media_shared_with_an_unfinished_job_stays(create_user, create_job, fake_minio):
    _settings(mode="on")
    user = create_user()
    done = _finished_job(create_job, fake_minio, user, days_ago=1)
    waiting = create_job(user, status=JobStatus.queued, input_key=done.input_key)

    _run()
    assert fake_minio.keys(UPLOADS, done.input_key) == [done.input_key]
    assert _job(done.id).media_purged_at is None

    _set_job(waiting.id, status=JobStatus.succeeded, finished_at=NOW - DAY)
    _run()
    assert fake_minio.keys(UPLOADS, done.input_key) == []
    # Both jobs of the upload are marked: its media is gone for both.
    assert _job(done.id).media_purged_at is not None
    assert _job(waiting.id).media_purged_at is not None


def test_media_max_days_without_delete_on_completion(create_user, create_job, fake_minio):
    _settings(mode="on", media_delete_on_completion=False, media_max_days=3)
    user = create_user()
    fresh = _finished_job(create_job, fake_minio, user, days_ago=1)
    old = _finished_job(create_job, fake_minio, user, days_ago=4)

    _run()

    assert _job(fresh.id).media_purged_at is None
    assert fake_minio.keys(UPLOADS, fresh.input_key) == [fresh.input_key]
    assert _job(old.id).media_purged_at is not None
    assert fake_minio.keys(UPLOADS, old.input_key) == []


def test_storage_error_keeps_the_row_and_is_retried(create_user, create_job, fake_minio):
    _settings(mode="on")
    user = create_user()
    job = _finished_job(create_job, fake_minio, user, days_ago=40)
    fake_minio.fail_prefixes.add(f"transcripts/{user.id}/{job.id}/")

    result = _run()

    assert _job(job.id) is not None and _artifacts(job.id)
    assert result.errors == 2  # the transcripts step and the job record step
    assert "object storage error" in result.error_summary
    # Fixed strings only: no key, no filename, no address in the run log.
    assert str(job.id) not in result.error_summary
    (run,) = _runs()
    assert run.errors == 2 and run.error_summary == result.error_summary
    (event,) = _audit(RETENTION_RUN)
    assert event.detail["errors"] == 2

    fake_minio.fail_prefixes.clear()
    retry = _run()
    assert _job(job.id) is None and retry.errors == 0


# ---- dry_run, off, the upgrade preview ----------------------------------------------------
def test_dry_run_counts_and_deletes_nothing(create_user, create_job, fake_minio):
    _settings(mode="dry_run", audit_days=90, audit_network_days=30)
    user = create_user()
    job = _finished_job(create_job, fake_minio, user, days_ago=31)
    with SyncSessionLocal() as db:
        db.add(AuditEvent(event_type="login_success", ts=NOW - 100 * DAY, source_ip="192.0.2.1"))
        db.add(AuditEvent(event_type="login_success", ts=NOW - 40 * DAY, source_ip="192.0.2.2"))
        db.commit()
    expected = retention.preview(policy.RetentionPolicy(**{**_policy_values(), "mode": "on"}))

    result = _run()

    assert _job(job.id) is not None and _artifacts(job.id)
    assert fake_minio.keys(UPLOADS, job.input_key) == [job.input_key]
    assert [r.source_ip for r in _audit("login_success")] == ["192.0.2.1", "192.0.2.2"]
    c = result.counts
    assert result.mode == "dry_run"
    for key in ("job_records", "transcripts", "media", "audit_deleted", "audit_network_stripped"):
        assert c[key] == expected[key] == 1, key
        assert key in c["preview"]
    assert c["transcript_bytes"] == 1234
    assert _audit(RETENTION_RUN) == []  # nothing changed: only the run log has it
    assert fake_minio.removed_prefixes == [] and fake_minio.removed_objects == []


def _policy_values() -> dict:
    with SyncSessionLocal() as db:
        return policy.from_columns(db.get(RuntimeSettings, 1))


def test_off_skips_every_time_based_step(create_user, create_job, fake_minio):
    _settings(mode="off")
    user = create_user()
    job = _finished_job(create_job, fake_minio, user, days_ago=400)

    result = _run()

    assert _job(job.id) is not None
    assert fake_minio.keys(UPLOADS, job.input_key) == [job.input_key]
    assert "job_records" not in result.counts and "media" not in result.counts
    assert result.mode == "off"


def test_locked_environment_cannot_bypass_the_upgrade_preview(
    create_user, create_job, fake_minio, monkeypatch
):
    # An upgraded installation: preview pending. RETENTION_LOCKED with
    # RETENTION_MODE=on in the environment still only counts.
    monkeypatch.setattr(settings, "retention_locked", True)
    monkeypatch.setattr(settings, "retention_mode", "on")
    _settings(mode="dry_run", preview_required=True)
    user = create_user()
    job = _finished_job(create_job, fake_minio, user, days_ago=31)
    fake_minio.lifecycle[UPLOADS] = {"": 3}  # the former minio-init rule

    result = _run()

    assert result.mode == "dry_run"
    assert _job(job.id) is not None
    assert fake_minio.keys(UPLOADS, job.input_key) == [job.input_key]
    # And no lifecycle rule deletes behind the preview's back.
    assert UPLOADS not in fake_minio.lifecycle and TRANSCRIPTS not in fake_minio.lifecycle

    # Only an admin's activation ends the preview.
    _settings(preview_required=False)
    assert _run().mode == "on"
    assert _job(job.id) is None


# ---- steps that run in every mode ---------------------------------------------------------
@pytest.mark.parametrize("mode", ["off", "dry_run", "on"])
def test_stale_jobs_are_failed_in_every_mode(create_user, create_job, fake_minio, mode):
    _settings(mode=mode)
    user = create_user()
    lost_pending = create_job(user, status=JobStatus.pending, created_at=NOW - timedelta(hours=2))
    fresh_pending = create_job(user, status=JobStatus.pending)
    lost_queued = create_job(user, status=JobStatus.queued, created_at=NOW - 8 * DAY)
    waiting = create_job(user, status=JobStatus.queued, created_at=NOW - 2 * DAY)
    dead = create_job(user, status=JobStatus.running, created_at=NOW - DAY)
    _set_job(dead.id, started_at=NOW - retention.running_stale_after() - timedelta(minutes=5))
    alive = create_job(user, status=JobStatus.running)
    _set_job(alive.id, started_at=NOW - timedelta(hours=1))
    fake_minio.put_object(UPLOADS, lost_queued.input_key, mtime=NOW - 8 * DAY)

    result = _run()

    for job in (lost_pending, lost_queued, dead):
        row = _job(job.id)
        assert row.status == JobStatus.failed, job
        assert row.error == retention.STALE_JOB_ERROR and row.finished_at is not None
    assert _job(fresh_pending.id).status == JobStatus.pending
    assert _job(waiting.id).status == JobStatus.queued
    assert _job(alive.id).status == JobStatus.running
    assert result.counts["stale_jobs"] == 3
    # Ending a job deletes nothing by itself. Once it is finished, its source media
    # follows the policy: in mode "on" it is older than media_max_days (3) and goes
    # in the same run; otherwise it stays.
    left = fake_minio.keys(UPLOADS, lost_queued.input_key)
    assert left == ([] if mode == "on" else [lost_queued.input_key])


def test_job_older_than_its_max_lifetime_is_failed_whatever_its_state(create_user, create_job):
    user = create_user()
    job = create_job(
        user,
        status=JobStatus.running,
        created_at=NOW - retention.job_max_lifetime() - timedelta(hours=1),
    )
    _set_job(job.id, started_at=NOW - timedelta(minutes=1))  # redelivered just now

    _run()

    assert _job(job.id).status == JobStatus.failed


@pytest.mark.parametrize("mode", ["off", "dry_run"])
def test_pending_erasures_finish_outside_mode_on(create_user, create_job, fake_minio, mode):
    _settings(mode=mode)
    leaving = create_user(deletion_requested_at=NOW - timedelta(minutes=5), disabled=True)
    job = create_job(leaving, status=JobStatus.canceled, finished_at=NOW)
    fake_minio.put_object(UPLOADS, job.input_key)
    fake_minio.put_object(TRANSCRIPTS, f"transcripts/{leaving.id}/{job.id}/result.txt")

    result = _run()

    assert _user(leaving.id) is None
    assert fake_minio.keys(UPLOADS, f"uploads/{leaving.id}/") == []
    assert fake_minio.keys(TRANSCRIPTS, f"transcripts/{leaving.id}/") == []
    assert result.counts["erasures_finished"] == 1
    assert result.counts["erasures_pending"] == 0


def test_erasure_waiting_for_a_running_job_stays_pending(create_user, create_job):
    leaving = create_user(deletion_requested_at=NOW, disabled=True)
    job = create_job(leaving, status=JobStatus.running)
    _set_job(job.id, started_at=NOW)

    result = _run()

    assert _user(leaving.id) is not None
    assert result.counts["erasures_pending"] == 1 and result.errors == 0


@pytest.mark.parametrize("mode", ["off", "dry_run", "on"])
def test_orphaned_objects_go_in_every_mode(create_user, create_job, fake_minio, mode):
    _settings(mode=mode)
    user = create_user()
    old = NOW - 2 * DAY
    gone_user = f"uploads/{uuid.uuid4()}/{uuid.uuid4()}/source.wav"
    unused = f"uploads/{user.id}/{uuid.uuid4()}/source.mp3"  # uploaded, never a job
    just_uploaded = f"uploads/{user.id}/{uuid.uuid4()}/source.mp3"
    in_use = create_job(user, status=JobStatus.queued)
    purged = create_job(
        user, status=JobStatus.failed, finished_at=NOW - DAY, media_purged_at=NOW - DAY
    )
    no_job = f"transcripts/{user.id}/{uuid.uuid4()}/result.txt"
    done = create_job(user, status=JobStatus.succeeded, finished_at=NOW - DAY)
    kept_transcript = f"transcripts/{user.id}/{done.id}/result.txt"
    cleared = create_job(
        user, status=JobStatus.succeeded, finished_at=NOW - DAY, artifacts_purged_at=NOW
    )
    late_transcript = f"transcripts/{user.id}/{cleared.id}/result.srt"
    foreign = "uploads/not-ours/readme.txt"
    for key in (gone_user, unused, in_use.input_key, purged.input_key, foreign):
        fake_minio.put_object(UPLOADS, key, mtime=old)
    fake_minio.put_object(UPLOADS, just_uploaded, mtime=NOW - timedelta(hours=1))
    for key in (no_job, kept_transcript, late_transcript):
        fake_minio.put_object(TRANSCRIPTS, key, mtime=old)

    result = _run()

    # Gone: no account, never used for a job, re-uploaded after its media was
    # purged, no job, job's transcripts already purged.
    assert fake_minio.keys(UPLOADS) == sorted([in_use.input_key, just_uploaded, foreign])
    assert fake_minio.keys(TRANSCRIPTS) == [kept_transcript]
    assert result.counts["orphan_uploads"] == 3
    assert result.counts["orphan_transcripts"] == 2


@pytest.mark.parametrize("mode", ["off", "on"])
def test_orphans_are_held_back_while_the_database_is_empty(create_user, fake_minio, capsys, mode):
    # pgdata lost or re-initialised: migrate created an empty schema (at most the
    # bootstrap admin), while every recording and transcript is still in MinIO,
    # which is not in the backup. The first run must not take them for orphans.
    _settings(mode=mode)
    old = NOW - 2 * DAY
    uploads = sorted(f"uploads/{uuid.uuid4()}/{uuid.uuid4()}/source.wav" for _ in range(3))
    transcripts = sorted(f"transcripts/{uuid.uuid4()}/{uuid.uuid4()}/result.txt" for _ in range(2))
    for key in uploads:
        fake_minio.put_object(UPLOADS, key, mtime=old)
    for key in transcripts:
        fake_minio.put_object(TRANSCRIPTS, key, mtime=old)

    for _ in ("no account", "the bootstrap admin, but no job"):
        result = _run()
        assert fake_minio.keys(UPLOADS) == uploads
        assert fake_minio.keys(TRANSCRIPTS) == transcripts
        c = result.counts
        assert c["orphan_uploads"] == 0 and c["orphan_transcripts"] == 0
        assert c["orphan_uploads_held"] == 3 and c["orphan_transcripts_held"] == 2
        assert result.errors == 2
        assert "held back, the database has no account or no job" in result.error_summary
        create_user(role=AppRole.admin)

    # Once the operator knows the database is the right one: from the CLI only.
    assert manage(["retention", "run", "--force-orphans"]) == 0
    assert fake_minio.keys(UPLOADS) == [] and fake_minio.keys(TRANSCRIPTS) == []
    capsys.readouterr()


def test_suspiciously_many_orphans_are_held_back(create_user, create_job, fake_minio):
    # A dump older than the objects (or a wrong database): most objects have no job.
    _settings(mode="off")  # only the steps that run in every mode
    user = create_user()
    old = NOW - 2 * DAY
    done = create_job(user, status=JobStatus.succeeded, finished_at=NOW - DAY)
    fake_minio.put_object(UPLOADS, done.input_key, mtime=old)
    newer = sorted(
        f"uploads/{user.id}/{uuid.uuid4()}/source.wav" for _ in range(retention.ORPHAN_HOLD_MIN)
    )
    for key in newer:
        fake_minio.put_object(UPLOADS, key, mtime=old)

    result = _run()

    assert fake_minio.keys(UPLOADS) == sorted([done.input_key, *newer])
    assert result.counts["orphan_uploads_held"] == retention.ORPHAN_HOLD_MIN
    assert "orphan_uploads: held back, too many" in result.error_summary

    # Fewer than the share: an ordinary cleanup (see test_orphaned_objects_go_in_every_mode).
    for _ in range(4 * retention.ORPHAN_HOLD_MIN):
        job = create_job(user, status=JobStatus.succeeded, finished_at=NOW - DAY)
        fake_minio.put_object(UPLOADS, job.input_key, mtime=old)
    result = _run()
    assert result.counts["orphan_uploads"] == retention.ORPHAN_HOLD_MIN
    assert "orphan_uploads_held" not in result.counts and result.errors == 0
    assert not set(newer) & set(fake_minio.keys(UPLOADS))


def test_forced_dry_run_changes_nothing_at_all(create_user, create_job, fake_minio):
    _settings(mode="on")
    leaving = create_user(deletion_requested_at=NOW, disabled=True)
    user = create_user()
    stale = create_job(user, status=JobStatus.pending, created_at=NOW - 2 * DAY)
    old = _finished_job(create_job, fake_minio, user, days_ago=40)
    orphan = f"uploads/{uuid.uuid4()}/{uuid.uuid4()}/source.wav"
    fake_minio.put_object(UPLOADS, orphan, mtime=NOW - 2 * DAY)

    result = _run(dry_run=True)

    assert _user(leaving.id) is not None
    assert _job(stale.id).status == JobStatus.pending
    assert _job(old.id) is not None
    assert orphan in fake_minio.keys(UPLOADS)
    assert fake_minio.lifecycle == {}
    c = result.counts
    assert result.mode == "dry_run"
    assert c["stale_jobs"] == 1 and c["orphan_uploads"] == 1 and c["job_records"] == 1
    assert c["erasures_pending"] == 1 and c["erasures_finished"] == 0
    assert {"stale_jobs", "orphan_uploads", "job_records"} <= set(c["preview"])
    assert _audit(RETENTION_RUN) == []


# ---- accounts, audit log, TOTP ------------------------------------------------------------
def test_inactive_accounts_are_erased_but_never_admins_or_disabled(
    create_user, create_job, fake_minio
):
    _settings(mode="on", inactive_account_days=30)
    long_ago = NOW - 40 * DAY
    idle = create_user(last_activity_at=long_ago)
    idle_admin = create_user(last_activity_at=long_ago, role=AppRole.admin)
    create_user(role=AppRole.admin)  # another admin, so the idle one could go
    kept_on_hold = create_user(last_activity_at=long_ago, disabled=True)
    active = create_user(last_activity_at=NOW - DAY)
    job = _finished_job(create_job, fake_minio, idle, days_ago=1)

    result = _run()

    assert _user(idle.id) is None
    assert fake_minio.keys(UPLOADS, job.input_key) == []
    for kept in (idle_admin, kept_on_hold, active):
        assert _user(kept.id) is not None
    assert result.counts["accounts"] == 1 and result.counts["erasures_finished"] == 1


def test_inactive_accounts_are_only_counted_in_dry_run(create_user):
    _settings(mode="dry_run", inactive_account_days=30)
    idle = create_user(last_activity_at=NOW - 40 * DAY)
    result = _run()
    assert _user(idle.id).deletion_requested_at is None
    assert result.counts["accounts"] == 1


def test_account_that_signed_in_meanwhile_is_not_erased(create_user):
    user = create_user(last_activity_at=NOW - DAY)
    with pytest.raises(erasure.NoLongerInactive):
        erasure.request_user_erasure(user.id, by="retention", inactive_before=NOW - 30 * DAY)
    assert _user(user.id).deletion_requested_at is None


def test_audit_network_data_and_rows_age_out_in_batches(create_user):
    _settings(mode="on", audit_days=90, audit_network_days=30)
    with SyncSessionLocal() as db:
        for age in (100, 100, 100, 40, 40, 40, 1):
            db.add(
                AuditEvent(
                    event_type="login_success",
                    ts=NOW - age * DAY,
                    source_ip="198.51.100.7",
                    user_agent="Mozilla/5.0",
                    correlation_id="req-1",
                )
            )
        db.commit()

    result = _run(batch_size=2)

    rows = [r for r in _audit() if r.event_type == "login_success"]
    assert len(rows) == 4  # three older than 90 days deleted
    stripped = [r for r in rows if r.ts < NOW - 30 * DAY]
    assert len(stripped) == 3
    assert all(r.source_ip is None and r.user_agent is None for r in stripped)
    assert all(r.correlation_id is None for r in stripped)
    (recent,) = [r for r in rows if r.ts > NOW - 30 * DAY]
    assert recent.source_ip == "198.51.100.7"
    assert result.counts["audit_deleted"] == 3
    assert result.counts["audit_network_stripped"] == 3


def test_unconfirmed_totp_secrets_are_cleared_after_a_day(create_user):
    _settings(mode="on")
    abandoned = create_user(totp_secret_enc=b"secret")
    fresh = create_user(totp_secret_enc=b"secret")
    enabled = create_user(totp_secret_enc=b"secret", totp_enabled=True)
    with SyncSessionLocal() as db:
        db.get(User, abandoned.id).totp_setup_at = NOW - 2 * DAY
        db.get(User, fresh.id).totp_setup_at = NOW - timedelta(hours=1)
        db.commit()

    result = _run()

    assert _user(abandoned.id).totp_secret_enc is None
    assert _user(abandoned.id).totp_setup_at is None
    assert _user(fresh.id).totp_secret_enc == b"secret"
    assert _user(enabled.id).totp_secret_enc == b"secret"
    assert result.counts["totp_cleared"] == 1


@pytest.mark.asyncio
async def test_totp_setup_records_when_the_secret_was_stored(
    client, create_user, login, csrf_headers
):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    resp = await client.post("/api/auth/totp/setup", headers=csrf_headers(client))
    assert resp.status_code == 200
    assert _user(user.id).totp_setup_at is not None


# ---- bucket lifecycle ----------------------------------------------------------------------
def test_lifecycle_rules_follow_the_mode(fake_minio):
    _settings(mode="on", media_max_days=3, transcript_days=30)
    fake_minio.lifecycle[UPLOADS] = {"": 3}  # rule set by hand / old minio-init

    result = _run()

    uploads_days = max(3 + policy.LIFECYCLE_GRACE_DAYS, retention.upload_lifecycle_min_days())
    assert fake_minio.lifecycle[UPLOADS] == {"uploads/": uploads_days}
    assert fake_minio.lifecycle[TRANSCRIPTS] == {"transcripts/": 37}
    assert result.counts["lifecycle"] == {"uploads": "ok", "transcripts": "ok"}

    # Preview (or off): no rule at all, so nothing expires before activation.
    _settings(mode="dry_run")
    _run()
    assert fake_minio.lifecycle == {}


def test_lifecycle_error_is_reported(fake_minio):
    _settings(mode="on")
    fake_minio.fail_lifecycle.add(TRANSCRIPTS)
    result = _run()
    assert result.counts["lifecycle"] == {"uploads": "ok", "transcripts": "error"}
    assert result.errors == 1 and "lifecycle" in result.error_summary


def test_lifecycle_with_one_shared_bucket(fake_minio, monkeypatch):
    monkeypatch.setattr(settings, "minio_bucket_transcripts", UPLOADS)
    _settings(mode="on", media_max_days=0, transcript_days=30)
    _run()
    assert fake_minio.lifecycle == {UPLOADS: {"transcripts/": 37}}
    _settings(mode="on", media_max_days=3)
    _run()
    assert set(fake_minio.lifecycle[UPLOADS]) == {"uploads/", "transcripts/"}


@pytest.mark.unit
def test_uploads_lifecycle_outlasts_every_unfinished_job():
    # Longer than an upload may wait for its job plus the longest a job stays
    # unfinished, plus the runs that fail a stale job.
    min_days = retention.upload_lifecycle_min_days(3600)
    bound = retention.ORPHAN_GRACE + retention.job_max_lifetime() + 2 * timedelta(hours=1)
    assert timedelta(days=min_days) > bound
    assert retention.job_max_lifetime() > retention.QUEUED_STALE_AFTER
    on = policy.EffectiveRetention(
        policy=policy.RetentionPolicy(
            mode="on",
            media_delete_on_completion=True,
            media_max_days=1,
            transcript_days=30,
            job_days=30,
            failed_job_days=7,
            audit_days=90,
            audit_network_days=30,
            inactive_account_days=0,
        ),
        mode="on",
        locked=False,
        preview_required=False,
    )
    wanted = retention.wanted_lifecycle(on)
    assert (
        wanted[settings.minio_bucket_uploads]["uploads/"] >= retention.upload_lifecycle_min_days()
    )


# ---- lock, budget, run log ----------------------------------------------------------------
def test_a_second_run_is_skipped_while_one_holds_the_lock():
    engine = create_engine(settings.database_url_sync)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT pg_advisory_lock(hashtext('skriptor:retention'))"))
            assert retention.run_retention(trigger="cli") is None
            assert manage(["retention", "run"]) == 1
            conn.execute(text("SELECT pg_advisory_unlock(hashtext('skriptor:retention'))"))
    finally:
        engine.dispose()
    assert _runs() == []
    assert retention.run_retention(trigger="cli") is not None


def test_time_budget_stops_the_run_and_the_next_one_continues(create_user, create_job, fake_minio):
    _settings(mode="on")
    user = create_user()
    job = _finished_job(create_job, fake_minio, user, days_ago=40)

    stopped = _run(budget=timedelta(0))
    assert stopped.incomplete and stopped.counts["incomplete"] is True
    assert _job(job.id) is not None
    # The lifecycle still follows the mode.
    assert stopped.counts["lifecycle"] == {"uploads": "ok", "transcripts": "ok"}

    asked_to_stop = _run(should_stop=lambda: True)
    assert asked_to_stop.incomplete and _job(job.id) is not None

    assert not _run().incomplete
    assert _job(job.id) is None


def test_run_log_keeps_counts_only(create_user, create_job, fake_minio):
    _settings(mode="on")
    user = create_user(email="private.person@example.com")
    job = _finished_job(create_job, fake_minio, user, days_ago=40)
    fake_minio.put_object(
        UPLOADS, f"uploads/{user.id}/{uuid.uuid4()}/source.wav", mtime=NOW - 2 * DAY
    )

    _run()

    (run,) = _runs()
    (event,) = _audit(RETENTION_RUN)
    for blob in (json.dumps(run.counts), json.dumps(event.detail), run.error_summary or ""):
        for secret in (user.email, "secret-meeting", str(user.id), str(job.id), "uploads/"):
            assert secret not in blob
    assert run.trigger == "cli" and run.mode == "on" and run.finished_at is not None


def test_run_log_is_pruned(create_user):
    _settings(mode="on", audit_days=90)
    with SyncSessionLocal() as db:
        for days, changed, errors in ((10, 0, 0), (10, 5, 0), (10, 0, 1), (120, 5, 0), (2, 0, 0)):
            db.add(
                RetentionRun(
                    started_at=NOW - days * DAY,
                    finished_at=NOW - days * DAY,
                    trigger="schedule",
                    mode="on",
                    counts={"changed": changed, "job_records": changed},
                    errors=errors,
                )
            )
        # A preview with would-be counts but no change is quiet as well.
        db.add(
            RetentionRun(
                started_at=NOW - 10 * DAY,
                trigger="schedule",
                mode="dry_run",
                counts={"changed": 0, "job_records": 7, "preview": ["job_records"]},
            )
        )
        db.commit()

    _run()

    kept = [(r.counts.get("changed"), r.errors, r.mode) for r in _runs()]
    # Quiet runs older than a week and runs older than max(audit_days, 90) go.
    assert (5, 0, "on") in kept and (0, 1, "on") in kept and (0, 0, "on") in kept
    assert len(kept) == 4  # those three and the new run


def test_run_requests_are_cleared_only_once_served():
    with SyncSessionLocal() as db:
        row = db.get(RuntimeSettings, 1)
        row.retention_run_requested_at = NOW
        before = row.updated_at
        db.commit()
    seen = retention.requested_run()
    assert seen is not None
    # A newer request (after the run started) stays for the next run.
    with SyncSessionLocal() as db:
        db.get(RuntimeSettings, 1).retention_run_requested_at = NOW + timedelta(seconds=5)
        db.commit()
    retention.clear_run_request(seen)
    assert retention.requested_run() is not None
    retention.clear_run_request(retention.requested_run())
    assert retention.requested_run() is None
    with SyncSessionLocal() as db:
        assert db.get(RuntimeSettings, 1).updated_at >= before


# ---- CLI ------------------------------------------------------------------------------------
def test_cli_preview_and_runs(create_user, create_job, fake_minio, capsys):
    _settings(mode="dry_run")
    user = create_user()
    job = _finished_job(create_job, fake_minio, user, days_ago=40)

    assert manage(["retention", "preview"]) == 0
    out = capsys.readouterr().out
    assert "Retention mode: dry_run" in out and "job_records" in out

    assert manage(["retention", "run", "--dry-run"]) == 0
    assert "(would be)" in capsys.readouterr().out
    assert _job(job.id) is not None

    assert manage(["retention", "run"]) == 0  # effective mode dry_run: counts only
    assert _job(job.id) is not None

    _settings(mode="on")
    assert manage(["retention", "run"]) == 0
    assert _job(job.id) is None
    assert [r.trigger for r in _runs()] == ["cli", "cli", "cli"]


def test_cli_run_reports_errors(create_user, create_job, fake_minio, capsys):
    _settings(mode="on")
    user = create_user()
    job = _finished_job(create_job, fake_minio, user, days_ago=40)
    fake_minio.fail_prefixes.add(f"transcripts/{user.id}/{job.id}/")
    assert manage(["retention", "run"]) == 1
    assert "object storage error" in capsys.readouterr().out


def test_preview_counts_match_what_a_run_does(create_user, create_job, fake_minio):
    _settings(mode="on", transcript_days=10, job_days=30)
    user = create_user()
    _finished_job(create_job, fake_minio, user, days_ago=15)
    _finished_job(create_job, fake_minio, user, days_ago=40)
    _finished_job(create_job, fake_minio, user, days_ago=9, status=JobStatus.failed)
    candidate = policy.RetentionPolicy(**_policy_values())

    expected = retention.preview(candidate)
    result = _run()

    for key in ("media", "transcripts", "transcript_bytes", "job_records", "failed_job_records"):
        assert result.counts[key] == expected[key], key


def _alembic(action: str, revision: str) -> None:
    cfg = Config()
    cfg.set_main_option(
        "script_location", str(pathlib.Path(__file__).resolve().parents[1] / "alembic")
    )
    getattr(command, action)(cfg, revision)


def test_migration_0005_round_trip(create_user, create_job):
    user = create_user(totp_secret_enc=b"pending-setup")
    create_job(user)
    try:
        _alembic("downgrade", "0004")
    finally:
        _alembic("upgrade", "head")
    # An unconfirmed setup from before the column gets the migration time.
    assert _user(user.id).totp_setup_at is not None
    with SyncSessionLocal() as db:
        assert db.execute(select(func.count()).select_from(Job)).scalar_one() == 1


# ---- upgrade of an existing installation (decision D3) -------------------------------------
def test_upgrade_from_0002_deletes_nothing_before_an_admin_activates(
    create_user, create_job, fake_minio, monkeypatch
):
    # An installation like the production one: accounts, old jobs with files and
    # transcripts, old audit rows with IP addresses, and the 3/30-day lifecycle
    # rules minio-init used to set.
    user = create_user()
    admin = create_user(role=AppRole.admin)
    done = _finished_job(create_job, fake_minio, user, days_ago=400)
    failed = _finished_job(create_job, fake_minio, user, days_ago=60, status=JobStatus.failed)
    with SyncSessionLocal() as db:
        for age in (500, 45):
            db.add(
                AuditEvent(
                    event_type="login_success",
                    actor_user_id=user.id,
                    ts=NOW - age * DAY,
                    source_ip="198.51.100.20",
                    user_agent="Mozilla/5.0",
                )
            )
        db.commit()
    fake_minio.lifecycle[UPLOADS] = {"": 3}
    fake_minio.lifecycle[TRANSCRIPTS] = {"": 30}
    objects = {b: fake_minio.keys(b) for b in (UPLOADS, TRANSCRIPTS)}

    try:
        _alembic("downgrade", "0002")
        # Worst case: the operator locked retention to RETENTION_MODE=on.
        monkeypatch.setattr(settings, "retention_mode", "on")
        monkeypatch.setattr(settings, "retention_locked", True)
    finally:
        _alembic("upgrade", "head")

    result = retention.run_retention(trigger="schedule")

    assert result is not None and result.mode == "dry_run"
    for job in (done, failed):
        row = _job(job.id)
        assert row is not None and row.original_filename == "secret-meeting.wav"
        assert row.media_purged_at is None and row.artifacts_purged_at is None
    assert _artifacts(done.id)
    assert {b: fake_minio.keys(b) for b in (UPLOADS, TRANSCRIPTS)} == objects
    assert fake_minio.removed_prefixes == [] and fake_minio.removed_objects == []
    rows = _audit("login_success")
    assert len(rows) == 2 and all(r.source_ip == "198.51.100.20" for r in rows)
    assert _user(user.id) is not None and _user(admin.id) is not None
    # The old lifecycle rules would go on deleting behind the preview: removed.
    assert fake_minio.lifecycle == {}
    assert result.counts["lifecycle"] == {"uploads": "ok", "transcripts": "ok"}
    # The preview shows what activation would do.
    c = result.counts
    assert (c["job_records"], c["failed_job_records"], c["audit_deleted"]) == (1, 1, 1)
    assert c["audit_network_stripped"] == 1
    assert {"job_records", "failed_job_records", "audit_deleted"} <= set(c["preview"])
    assert c["changed"] == 0
    assert _audit(RETENTION_RUN) == []

    # Only an admin's activation ends the preview; then the periods apply.
    _settings(preview_required=False)
    active = retention.run_retention(trigger="schedule")
    assert active.mode == "on"
    assert _job(done.id) is None and _job(failed.id) is None
    assert fake_minio.keys(UPLOADS) == [] and fake_minio.keys(TRANSCRIPTS) == []
    assert set(fake_minio.lifecycle) == {UPLOADS, TRANSCRIPTS}


# ---- stuck jobs and erasures -----------------------------------------------------------------
def test_stale_running_job_of_an_account_being_erased(create_user, create_job, fake_minio):
    # The worker died hours ago: the job is failed and the erasure finishes.
    _settings(mode="off")
    leaving = create_user(deletion_requested_at=NOW - DAY, disabled=True)
    job = create_job(leaving, status=JobStatus.running, created_at=NOW - DAY)
    _set_job(job.id, started_at=NOW - retention.running_stale_after() - timedelta(hours=1))
    fake_minio.put_object(UPLOADS, job.input_key)

    result = _run()

    assert result.counts["stale_jobs"] == 1
    assert result.counts["erasures_finished"] == 1
    assert _user(leaving.id) is None and _job(job.id) is None
    assert fake_minio.keys(UPLOADS, f"uploads/{leaving.id}/") == []


def test_a_running_job_within_its_time_limit_is_left_alone(create_user, create_job):
    user = create_user()
    job = create_job(user, status=JobStatus.running, created_at=NOW - 3 * DAY)
    # The current time, not the module's NOW: the run compares with the database clock, and
    # a long or suspended test session would otherwise push the job past the limit.
    now = datetime.now(UTC)
    _set_job(job.id, started_at=now - retention.running_stale_after() + timedelta(minutes=30))
    _run()
    assert _job(job.id).status == JobStatus.running


# ---- lifecycle follows settings changes without waiting for a run ----------------------------
def test_sync_lifecycle_applies_the_current_settings(fake_minio):
    _settings(mode="on", media_max_days=3, transcript_days=30)
    assert retention.sync_lifecycle() == {"uploads": "ok", "transcripts": "ok"}
    assert fake_minio.lifecycle[TRANSCRIPTS] == {"transcripts/": 37}

    # A longer period reaches the bucket at once (the old rule would delete earlier).
    _settings(transcript_days=365, job_days=365)
    retention.sync_lifecycle()
    assert fake_minio.lifecycle[TRANSCRIPTS] == {"transcripts/": 372}

    # Preview or off: no rule at all.
    _settings(mode="off")
    retention.sync_lifecycle()
    assert fake_minio.lifecycle == {}
    assert _runs() == []  # not a run: nothing in the run log


def test_sync_lifecycle_waits_while_a_run_holds_the_lock(fake_minio):
    _settings(mode="on")
    engine = create_engine(settings.database_url_sync)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT pg_advisory_lock(hashtext('skriptor:retention'))"))
            assert retention.sync_lifecycle() is None
            assert fake_minio.lifecycle == {}
            conn.execute(text("SELECT pg_advisory_unlock(hashtext('skriptor:retention'))"))
    finally:
        engine.dispose()


def test_settings_state_reports_requests_and_changes():
    requested, version = retention.settings_state()
    assert requested is None and version is not None
    _settings(audit_days=120)
    assert retention.settings_state()[1] > version
