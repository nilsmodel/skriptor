"""Retention engine at its edges (app/privacy/retention.py), against real Postgres
and Redis with the in-memory MinIO fake: rows another transaction holds or
changes between the selection and the row lock wait for the next run, storage
errors and unexpected errors are recorded per item or per step while the rest of
the run goes on, periods of 0 select nothing, objects without a job are listed
batch by batch, keys of other shapes are left alone or removed one by one, a
deleted job record takes its upload along unless another job uses it, and the
run lock and the run log at their limits."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.db import SyncSessionLocal
from app.models import (
    ArtifactKind,
    AuditEvent,
    Job,
    JobStatus,
    RetentionRun,
    RuntimeSettings,
    TranscriptArtifact,
    User,
)
from app.privacy import erasure, policy, retention
from app.storage import minio_client
from tests.log_recorder import record_log

UPLOADS = settings.minio_bucket_uploads
TRANSCRIPTS = settings.minio_bucket_transcripts
NOW = datetime.now(UTC)
DAY = timedelta(days=1)
# How long a run may take while another transaction holds some of its rows (it
# takes well under a second when it skips them).
_RUN_WAIT = 20.0


# ---- helpers ------------------------------------------------------------------------
def _settings(**retention_values) -> None:
    with SyncSessionLocal() as db:
        row = db.get(RuntimeSettings, 1)
        for name, value in retention_values.items():
            setattr(row, f"retention_{name}", value)
        db.commit()


def _policy_values() -> dict:
    with SyncSessionLocal() as db:
        return policy.from_columns(db.get(RuntimeSettings, 1))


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


def _audit(event_type: str) -> list[AuditEvent]:
    with SyncSessionLocal() as db:
        stmt = select(AuditEvent).where(AuditEvent.event_type == event_type)
        return list(db.execute(stmt.order_by(AuditEvent.ts)).scalars())


def _runs() -> list[RetentionRun]:
    with SyncSessionLocal() as db:
        return list(db.execute(select(RetentionRun).order_by(RetentionRun.started_at)).scalars())


def _finished_job(create_job, fake_minio, user, *, days_ago: float, status=JobStatus.succeeded):
    """A finished job with its source media and (when succeeded) one transcript."""
    end = NOW - timedelta(days=days_ago)
    job = create_job(user, status=status, created_at=end - timedelta(hours=1), finished_at=end)
    if status == JobStatus.succeeded:
        key = f"transcripts/{user.id}/{job.id}/result.txt"
        with SyncSessionLocal() as db:
            db.add(
                TranscriptArtifact(job_id=job.id, kind=ArtifactKind.txt, object_key=key, bytes=10)
            )
            db.commit()
        fake_minio.put_object(TRANSCRIPTS, key, b"transcript")
    fake_minio.put_object(UPLOADS, job.input_key, b"audio")
    return job


def _run(**kwargs) -> retention.RunResult:
    result = retention.run_retention(trigger="cli", **kwargs)
    assert result is not None
    return result


def _after_selection(monkeypatch, action) -> list[bool]:
    """Run ``action`` once, right after a step selected its first batch of rows:
    what another transaction does between the selection and the row lock. The
    returned list is non-empty once it ran."""
    real = retention._Run.batches
    ran: list[bool] = []

    def batches(self, build, id_col):
        for rows in real(self, build, id_col):
            if not ran:
                ran.append(True)
                action()
            yield rows

    monkeypatch.setattr(retention._Run, "batches", batches)
    return ran


# ---- rows held or changed by another transaction -------------------------------------
def test_rows_another_transaction_holds_wait_for_the_next_run(create_user, create_job, fake_minio):
    _settings(mode="on", transcript_days=10, job_days=30)
    user = create_user()
    stale = create_job(user, status=JobStatus.pending, created_at=NOW - timedelta(hours=2))
    expiring = _finished_job(create_job, fake_minio, user, days_ago=15)
    _set_job(expiring.id, media_purged_at=NOW - 14 * DAY)  # only its transcripts are due
    failed = _finished_job(create_job, fake_minio, user, days_ago=8, status=JobStatus.failed)
    held = [stale.id, expiring.id, failed.id]

    engine = create_engine(settings.database_url_sync)
    results: list[retention.RunResult] = []
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT id FROM jobs WHERE id = ANY(:ids) FOR UPDATE"), {"ids": held})
            # In a thread with a bounded wait: a run that waited for these locks
            # instead of skipping them would wait for this test forever.
            run = threading.Thread(target=lambda: results.append(_run()))
            run.start()
            run.join(timeout=_RUN_WAIT)
            waited_for_the_locks = run.is_alive()
            conn.rollback()  # releases the rows; a waiting run goes on
            run.join()
    finally:
        engine.dispose()

    assert not waited_for_the_locks, "the run waited for rows another transaction holds"
    (during,) = results
    # Not an error: every held row is skipped and keeps its state.
    assert during.errors == 0
    c = during.counts
    assert (c["stale_jobs"], c["media"], c["transcripts"], c["failed_job_records"]) == (0, 0, 0, 0)
    assert c["transcript_bytes"] == 0
    assert _job(stale.id).status == JobStatus.pending
    kept = _job(expiring.id)
    assert kept.artifacts_purged_at is None and kept.original_filename == "audio.wav"
    assert _job(failed.id) is not None and _job(failed.id).media_purged_at is None
    # Objects go first; the rows follow once they are free.
    assert fake_minio.keys(TRANSCRIPTS, f"transcripts/{user.id}/{expiring.id}/") == []
    assert fake_minio.keys(UPLOADS, failed.input_key) == []

    after = _run()

    assert after.errors == 0
    assert after.counts["stale_jobs"] == 1
    assert _job(stale.id).status == JobStatus.failed
    assert after.counts["transcripts"] == 1
    purged = _job(expiring.id)
    assert purged.artifacts_purged_at is not None and purged.original_filename is None
    assert after.counts["failed_job_records"] == 1
    assert _job(failed.id) is None


def test_a_stale_job_a_worker_took_after_the_selection_keeps_running(
    create_user, create_job, monkeypatch
):
    user = create_user()
    # Queued past QUEUED_STALE_AFTER, still well within job_max_lifetime().
    waited = NOW - retention.QUEUED_STALE_AFTER - timedelta(hours=1)
    taken = create_job(user, status=JobStatus.queued, created_at=waited)
    lost = create_job(user, status=JobStatus.queued, created_at=waited)

    def worker_takes_it() -> None:
        _set_job(taken.id, status=JobStatus.running, stage="download", started_at=datetime.now(UTC))

    ran = _after_selection(monkeypatch, worker_takes_it)

    result = _run()

    assert ran
    row = _job(taken.id)
    assert row.status == JobStatus.running
    assert row.error is None and row.finished_at is None
    # The rest of the batch is still checked one by one: the lost one is failed.
    gone = _job(lost.id)
    assert gone.status == JobStatus.failed and gone.error == retention.STALE_JOB_ERROR
    assert result.counts["stale_jobs"] == 1 and result.errors == 0


def test_media_a_new_job_took_after_the_selection_stays(
    create_user, create_job, fake_minio, monkeypatch
):
    _settings(mode="on")
    user = create_user()
    done = _finished_job(create_job, fake_minio, user, days_ago=1)
    newcomer: list = []
    ran = _after_selection(
        monkeypatch,
        lambda: newcomer.append(
            create_job(user, status=JobStatus.queued, input_key=done.input_key)
        ),
    )

    result = _run()

    assert ran and newcomer
    assert fake_minio.keys(UPLOADS, done.input_key) == [done.input_key]
    assert _job(done.id).media_purged_at is None
    assert result.counts["media"] == 0 and result.errors == 0


def test_accounts_that_changed_after_the_selection_are_spared(create_user, monkeypatch):
    _settings(mode="on", inactive_account_days=30)
    back = create_user(last_activity_at=NOW - 40 * DAY)
    gone = create_user(last_activity_at=NOW - 40 * DAY)

    def meanwhile() -> None:
        with SyncSessionLocal() as db:
            db.get(User, back.id).last_activity_at = datetime.now(UTC)  # signed in again
            db.delete(db.get(User, gone.id))  # erased by an admin
            db.commit()

    ran = _after_selection(monkeypatch, meanwhile)

    result = _run()

    assert ran
    row = _user(back.id)
    assert row.deletion_requested_at is None and row.disabled is False
    assert result.counts["accounts"] == 0
    assert result.errors == 0 and result.error_summary is None


def test_an_account_erasure_that_cannot_be_requested_is_reported(create_user, monkeypatch):
    _settings(mode="on", inactive_account_days=30)
    idle = create_user(last_activity_at=NOW - 40 * DAY)
    log = record_log(monkeypatch, retention)

    def unavailable(*args, **kwargs):
        raise ConnectionError(f"lost the database while erasing {idle.email}")

    monkeypatch.setattr(erasure, "request_user_erasure", unavailable)

    result = _run()

    assert _user(idle.id).deletion_requested_at is None
    assert result.counts["accounts"] == 0
    assert result.errors == 1
    assert result.error_summary == "accounts: erasure could not be requested (1)"
    # The type only: the exception text may carry an address.
    assert ("error", "retention_account_erasure_failed", {"error": "ConnectionError"}) in log.calls


# ---- pending erasures ------------------------------------------------------------------
def test_erasures_that_fail_are_reported_and_the_others_finish(
    create_user, fake_minio, monkeypatch
):
    broken = create_user(deletion_requested_at=NOW - 3 * DAY, disabled=True)
    no_storage = create_user(deletion_requested_at=NOW - 2 * DAY, disabled=True)
    fine = create_user(deletion_requested_at=NOW - DAY, disabled=True)
    fake_minio.put_object(UPLOADS, f"uploads/{no_storage.id}/{uuid.uuid4()}/source.wav")
    fake_minio.fail_prefixes.add(f"uploads/{no_storage.id}/")
    real_destroy = erasure.destroy_all_user_sessions_sync

    def destroy(user_id: str) -> None:
        if user_id == broken.id_str:
            raise KeyError("session index in an unexpected state")
        real_destroy(user_id)

    monkeypatch.setattr(erasure, "destroy_all_user_sessions_sync", destroy)
    log = record_log(monkeypatch, retention)

    result = _run()

    assert _user(broken.id) is not None and _user(no_storage.id) is not None
    assert _user(fine.id) is None
    assert result.counts["erasures_finished"] == 1
    assert result.counts["erasures_pending"] == 2
    assert result.errors == 2
    assert result.error_summary == (
        "erasures: an account could not be erased (1); "
        "erasures: object storage or Redis unavailable (1)"
    )
    assert ("error", "retention_erasure_failed", {"error": "KeyError"}) in log.calls


# ---- objects without a job -------------------------------------------------------------
def test_orphans_are_found_batch_by_batch_and_foreign_keys_stay(
    create_user, create_job, fake_minio
):
    _settings(mode="off")  # only the steps that run in every mode
    user = create_user()
    job = create_job(user, status=JobStatus.succeeded, finished_at=NOW - DAY)
    old = NOW - 2 * DAY
    orphans = [f"uploads/{user.id}/{uuid.uuid4()}/source.wav" for _ in range(3)]
    strays = [f"transcripts/{user.id}/{uuid.uuid4()}/result.txt" for _ in range(2)]
    # Not of the app's shape, even where they start like it: never touched.
    foreign_uploads = [
        "uploads/zz-other-app/readme.txt",
        f"uploads/{user.id}/{uuid.uuid4()}/source.wav/sidecar",
        f"uploads/{str(user.id).upper()}/{uuid.uuid4()}/source.wav",
        f"uploads/{user.id}/not-an-upload-id/source.wav",
    ]
    foreign_transcripts = [
        "transcripts/zz-other-app/readme.txt",
        f"transcripts/{user.id}/{uuid.uuid4()}/result.txt/extra",
        f"transcripts/{user.id}/{str(uuid.uuid4()).upper()}/result.txt",
    ]
    for key in (*orphans, job.input_key, *foreign_uploads):
        fake_minio.put_object(UPLOADS, key, mtime=old)
    for key in (*strays, *foreign_transcripts):
        fake_minio.put_object(TRANSCRIPTS, key, mtime=old)

    result = _run(batch_size=1)

    assert fake_minio.keys(UPLOADS) == sorted([job.input_key, *foreign_uploads])
    assert fake_minio.keys(TRANSCRIPTS) == sorted(foreign_transcripts)
    assert result.counts["orphan_uploads"] == 3
    assert result.counts["orphan_transcripts"] == 2
    assert result.errors == 0


def test_storage_errors_while_listing_or_removing_orphans_are_reported(
    create_user, create_job, fake_minio, monkeypatch
):
    _settings(mode="off")
    user = create_user()
    create_job(user, status=JobStatus.succeeded, finished_at=NOW - DAY)
    old = NOW - 2 * DAY
    upload = f"uploads/{user.id}/{uuid.uuid4()}/source.wav"
    stuck = f"transcripts/{user.id}/{uuid.uuid4()}/result.txt"
    removable = f"transcripts/{user.id}/{uuid.uuid4()}/result.srt"
    fake_minio.put_object(UPLOADS, upload, mtime=old)
    for key in (stuck, removable):
        fake_minio.put_object(TRANSCRIPTS, key, mtime=old)
    fake_minio.fail_prefixes.add(stuck)
    real_iter = minio_client.iter_objects

    def iter_objects(bucket, prefix, *, older_than=None):
        if bucket == UPLOADS:
            raise minio_client.StorageError("listing failed")
        yield from real_iter(bucket, prefix, older_than=older_than)

    monkeypatch.setattr(minio_client, "iter_objects", iter_objects)

    result = _run()

    assert fake_minio.keys(UPLOADS) == [upload]
    assert fake_minio.keys(TRANSCRIPTS) == [stuck]
    assert result.counts["orphan_uploads"] == 0
    assert result.counts["orphan_transcripts"] == 1
    assert result.errors == 2
    assert result.error_summary == (
        "orphan_transcripts: object storage error (1); "
        "orphan_uploads: object storage error while listing (1)"
    )


# ---- source media --------------------------------------------------------------------
def test_media_that_cannot_be_deleted_is_tried_again(create_user, create_job, fake_minio):
    _settings(mode="on")
    user = create_user()
    job = _finished_job(create_job, fake_minio, user, days_ago=1)
    fake_minio.fail_prefixes.add(job.input_key.rsplit("/", 1)[0] + "/")

    first = _run()

    assert _job(job.id).media_purged_at is None
    assert fake_minio.keys(UPLOADS, job.input_key) == [job.input_key]
    assert first.counts["media"] == 0
    assert first.errors == 1 and first.error_summary == "media: object storage error (1)"

    fake_minio.fail_prefixes.clear()
    second = _run()
    assert second.counts["media"] == 1 and second.errors == 0
    assert _job(job.id).media_purged_at is not None
    assert fake_minio.keys(UPLOADS, job.input_key) == []


def test_media_under_an_unexpected_key_goes_as_a_single_object(create_user, create_job, fake_minio):
    _settings(mode="on")
    user = create_user()
    # Directly under the account's folder: deleting its "folder" would take the
    # account's other uploads along.
    loose = f"uploads/{user.id}/source.wav"
    neighbour = f"uploads/{user.id}/{uuid.uuid4()}/other.wav"
    job = create_job(user, status=JobStatus.failed, finished_at=NOW - DAY, input_key=loose)
    fake_minio.put_object(UPLOADS, loose)
    fake_minio.put_object(UPLOADS, neighbour)

    result = _run()

    assert fake_minio.removed_objects == [(UPLOADS, loose)]
    assert fake_minio.removed_prefixes == []
    assert fake_minio.keys(UPLOADS) == [neighbour]
    assert _job(job.id).media_purged_at is not None
    assert result.counts["media"] == 1


# ---- job records -----------------------------------------------------------------------
def test_a_deleted_record_takes_its_upload_unless_another_job_uses_it(
    create_user, create_job, fake_minio
):
    # Source media kept until the record goes: only the record steps delete it.
    _settings(mode="on", media_delete_on_completion=False, media_max_days=0, failed_job_days=7)
    user = create_user()
    alone = _finished_job(create_job, fake_minio, user, days_ago=8, status=JobStatus.failed)
    recording = f"uploads/{user.id}/{uuid.uuid4()}/source.wav"
    sharing = create_job(
        user, status=JobStatus.failed, input_key=recording, finished_at=NOW - 8 * DAY
    )
    # The same recording transcribed again later; its record is kept.
    again = create_job(user, status=JobStatus.succeeded, input_key=recording, finished_at=NOW - DAY)
    # Written just now (no age): the orphan cleanup leaves the uploads alone.
    fake_minio.put_object(UPLOADS, recording)

    result = _run()

    assert result.counts["failed_job_records"] == 2 and result.errors == 0
    assert _job(alone.id) is None and _job(sharing.id) is None
    assert fake_minio.keys(UPLOADS, alone.input_key) == []
    assert fake_minio.keys(UPLOADS, recording) == [recording]
    assert _job(again.id).media_purged_at is None
    assert result.counts["orphan_uploads"] == 0


# ---- unexpected errors: one step fails, the run goes on --------------------------------
def test_an_unexpected_error_fails_one_step_and_the_next_steps_still_run(
    create_user, create_job, fake_minio, monkeypatch
):
    _settings(mode="on", transcript_days=10, job_days=30)
    user = create_user()
    job = _finished_job(create_job, fake_minio, user, days_ago=15)
    real_remove = minio_client.remove_prefix_strict

    def remove_prefix_strict(bucket, prefix):
        if bucket == UPLOADS:
            raise TimeoutError(f"timed out removing {prefix}")
        return real_remove(bucket, prefix)

    monkeypatch.setattr(minio_client, "remove_prefix_strict", remove_prefix_strict)
    log = record_log(monkeypatch, retention)

    result = _run()

    # The media step failed as a whole ...
    assert _job(job.id).media_purged_at is None
    assert fake_minio.keys(UPLOADS, job.input_key) == [job.input_key]
    assert result.errors == 1 and result.error_summary == "media: step failed (1)"
    assert ("error", "retention_step_failed", {"step": "media", "error": "TimeoutError"}) in (
        log.calls
    )
    # ... and the transcripts step after it still ran.
    assert result.counts["transcripts"] == 1
    assert _job(job.id).artifacts_purged_at is not None
    assert fake_minio.keys(TRANSCRIPTS, f"transcripts/{user.id}/{job.id}/") == []


def test_an_unexpected_lifecycle_failure_is_reported(fake_minio, monkeypatch):
    _settings(mode="on")

    def reconcile_lifecycle(bucket, rules):
        raise ValueError("malformed lifecycle configuration")

    monkeypatch.setattr(minio_client, "reconcile_lifecycle", reconcile_lifecycle)
    log = record_log(monkeypatch, retention)

    result = _run()

    assert "lifecycle" not in result.counts
    assert result.errors == 1 and result.error_summary == "lifecycle: step failed (1)"
    expected = ("error", "retention_step_failed", {"step": "lifecycle", "error": "ValueError"})
    assert expected in log.calls
    (run,) = _runs()
    assert run.errors == 1 and run.error_summary == "lifecycle: step failed (1)"


# ---- periods of 0 --------------------------------------------------------------------
def test_periods_of_zero_select_nothing(create_user, create_job, fake_minio):
    _settings(
        mode="on",
        media_delete_on_completion=False,
        media_max_days=0,
        transcript_days=0,
        job_days=0,
        failed_job_days=0,
        audit_days=0,
        audit_network_days=0,
        inactive_account_days=0,
    )
    user = create_user(last_activity_at=NOW - 3000 * DAY)
    done = _finished_job(create_job, fake_minio, user, days_ago=3000)
    failed = _finished_job(create_job, fake_minio, user, days_ago=3000, status=JobStatus.failed)
    with SyncSessionLocal() as db:
        db.add(AuditEvent(event_type="login_success", ts=NOW - 3000 * DAY, source_ip="192.0.2.9"))
        db.commit()

    counts = retention.preview(policy.RetentionPolicy(**_policy_values()))
    result = _run()

    for key in (*retention.PREVIEW_DELETION_KEYS, "transcript_bytes"):
        assert counts[key] == 0, key
        assert result.counts[key] == 0, key
    assert result.counts["changed"] == 0 and result.errors == 0
    for job in (done, failed):
        row = _job(job.id)
        assert row.media_purged_at is None and row.artifacts_purged_at is None
    assert len(fake_minio.keys(UPLOADS)) == 2 and len(fake_minio.keys(TRANSCRIPTS)) == 1
    assert [e.source_ip for e in _audit("login_success")] == ["192.0.2.9"]
    # No period, no lifecycle rule either.
    assert fake_minio.lifecycle == {}


def test_audit_log_kept_forever_still_loses_its_network_data(create_user):
    _settings(mode="on", audit_days=0, audit_network_days=30)
    with SyncSessionLocal() as db:
        db.add(
            AuditEvent(
                event_type="login_success",
                ts=NOW - 3000 * DAY,
                source_ip="198.51.100.7",
                user_agent="Mozilla/5.0",
                correlation_id="req-1",
            )
        )
        # The run history follows the audit log: an old run that changed
        # something stays while the audit log is kept; quiet runs still go.
        db.add(
            RetentionRun(
                started_at=NOW - 400 * DAY,
                trigger="schedule",
                mode="on",
                counts={"changed": 5, "job_records": 5},
            )
        )
        db.add(
            RetentionRun(
                started_at=NOW - 10 * DAY, trigger="schedule", mode="on", counts={"changed": 0}
            )
        )
        db.commit()

    result = _run()

    (event,) = _audit("login_success")
    assert (event.source_ip, event.user_agent, event.correlation_id) == (None, None, None)
    assert result.counts["audit_deleted"] == 0
    assert result.counts["audit_network_stripped"] == 1
    kept = [(r.counts.get("changed"), r.started_at < NOW - 300 * DAY) for r in _runs()]
    assert kept == [(5, True), (1, False)]


# ---- the run lock ----------------------------------------------------------------------
class _UnlockFails:
    """A connection on which taking the lock works and releasing it fails."""

    def __init__(self, conn) -> None:
        self.conn = conn
        self.invalidated = False
        self.closed = False

    def execute(self, statement, params=None):
        if "pg_advisory_unlock" in str(statement):
            raise OperationalError(str(statement), params, ConnectionError("connection reset"))
        return self.conn.execute(statement, params)

    def commit(self) -> None:
        self.conn.commit()

    def invalidate(self) -> None:
        self.invalidated = True
        self.conn.invalidate()

    def close(self) -> None:
        self.closed = True
        self.conn.close()


def test_a_lock_that_cannot_be_released_takes_its_connection_along(monkeypatch):
    real_engine = retention.sync_engine
    opened: list[_UnlockFails] = []

    def connect() -> _UnlockFails:
        opened.append(_UnlockFails(real_engine.connect()))
        return opened[-1]

    monkeypatch.setattr(retention, "sync_engine", SimpleNamespace(connect=connect))
    with retention.run_lock() as acquired:
        assert acquired
    monkeypatch.setattr(retention, "sync_engine", real_engine)

    (conn,) = opened
    # Never back into the pool while it may still hold the lock.
    assert conn.invalidated and conn.closed
    # The session that held the lock is gone, and the lock with it. A bounded wait,
    # not a poll: the server ends the session as soon as the socket closes.
    engine = create_engine(settings.database_url_sync)
    try:
        with engine.connect() as other:
            other.execute(text("SET lock_timeout = '5s'"))
            other.execute(text("SELECT pg_advisory_lock(hashtext('skriptor:retention'))"))
            other.execute(text("SELECT pg_advisory_unlock(hashtext('skriptor:retention'))"))
    finally:
        engine.dispose()
