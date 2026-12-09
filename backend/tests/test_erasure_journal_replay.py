"""Erasure journal (app/privacy/journal.py) beyond the happy path: an atomic
rewrite that fails, mirroring in batches, the maintenance tick's log lines, a
file that needs no rewrite, ``forget`` without a file, and the replay of a
restore when a job went with its account, a restored job is still queued, the
object storage fails, or an account changes or breaks during the replay."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select

from app import redis_client
from app.audit import ERASURE_REPLAYED
from app.config import settings
from app.db import SyncSessionLocal
from app.models import AuditEvent, ErasureJournal, Job, JobStatus, User
from app.privacy import erasure, journal
from app.redis_client import sync_control_redis
from app.storage import minio_client
from tests.log_recorder import record_log

UPLOADS = settings.minio_bucket_uploads
TRANSCRIPTS = settings.minio_bucket_transcripts
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _entry(kind="user", subject=None, ts=T0) -> journal.Entry:
    return journal.Entry(kind=kind, subject_id=subject or uuid.uuid4(), ts=ts)


def _add(kind: str, subject: uuid.UUID, ts: datetime, *, mirrored: bool = False) -> None:
    with SyncSessionLocal() as db:
        db.add(
            ErasureJournal(
                kind=kind, subject_id=subject, ts=ts, mirrored_at=ts if mirrored else None
            )
        )
        db.commit()


def _subjects() -> list[uuid.UUID]:
    with SyncSessionLocal() as db:
        stmt = select(ErasureJournal.subject_id).order_by(ErasureJournal.id)
        return list(db.execute(stmt).scalars())


def _exists(model, subject_id) -> bool:
    with SyncSessionLocal() as db:
        return db.get(model, subject_id) is not None


def _replayed() -> list[dict]:
    with SyncSessionLocal() as db:
        stmt = select(AuditEvent.detail).where(AuditEvent.event_type == ERASURE_REPLAYED)
        return list(db.execute(stmt).scalars())


# ---- the file ------------------------------------------------------------------------
@pytest.mark.unit
def test_a_failed_rewrite_keeps_the_old_file_and_leaves_no_temp_file(tmp_path, monkeypatch):
    path = tmp_path / journal.FILE_NAME
    old = journal.to_line(_entry()) + "\n"
    path.write_text(old)

    def disk_full(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(journal.os, "replace", disk_full)

    with pytest.raises(OSError, match="No space left"):
        journal._rewrite(path, [_entry("job"), _entry("user")])

    assert path.read_text() == old
    assert [p.name for p in tmp_path.iterdir()] == [journal.FILE_NAME]


def test_mirror_appends_in_batches(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "_MIRROR_BATCH", 2)
    path = tmp_path / journal.FILE_NAME
    subjects = [uuid.uuid4() for _ in range(5)]
    for i, subject in enumerate(subjects):
        _add("user" if i % 2 else "job", subject, T0 + timedelta(minutes=i))

    assert journal.mirror(path) == 5

    entries, bad = journal.read_entries(path)
    assert bad == 0 and [e.subject_id for e in entries] == subjects
    with SyncSessionLocal() as db:
        unmirrored = select(ErasureJournal).where(ErasureJournal.mirrored_at.is_(None))
        assert db.execute(unmirrored).first() is None
    assert journal.mirror(path) == 0


def test_maintenance_tick_mirrors_every_poll_and_prunes_once_a_day(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "erasure_journal_dir", str(tmp_path))
    monkeypatch.setattr(settings, "erasure_journal_days", 30)
    log = record_log(monkeypatch, journal)
    now = datetime.now(UTC)
    old, recent = uuid.uuid4(), uuid.uuid4()
    _add("user", old, now - timedelta(days=40))
    _add("job", recent, now - timedelta(days=1))

    journal.maintenance_tick(prune_now=False)

    assert log.calls == [("info", "erasure_journal_mirrored", {"entries": 2})]
    assert _subjects() == [old, recent]  # not pruned between the daily runs

    journal.maintenance_tick(prune_now=True)

    assert log.calls[1:] == [("info", "erasure_journal_pruned", {"rows": 1, "lines": 1})]
    assert _subjects() == [recent]
    entries, _ = journal.read_entries(tmp_path / journal.FILE_NAME)
    assert [e.subject_id for e in entries] == [recent]


def test_prune_leaves_a_file_with_nothing_to_drop_untouched(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "erasure_journal_days", 30)
    path = tmp_path / journal.FILE_NAME
    # Spacing a rewrite would normalise: shows whether the file was rewritten.
    line = json.dumps({"ts": T0.isoformat(), "kind": "user", "id": str(uuid.uuid4())})
    path.write_text(line + "\n")
    inode = path.stat().st_ino

    assert journal.prune(path, now=T0 + timedelta(days=1)) == (0, 0)

    assert path.read_text() == line + "\n"
    assert path.stat().st_ino == inode


def test_forget_without_a_file_or_without_the_subject_in_it(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "erasure_journal_dir", "")
    subject = uuid.uuid4()
    _add("user", subject, T0, mirrored=True)

    assert journal.forget(subject) == (1, 0)  # no journal directory: the table only
    assert _subjects() == []

    path = tmp_path / journal.FILE_NAME
    journal._rewrite(path, [_entry("job")])
    content = path.read_text()
    inode = path.stat().st_ino
    assert journal.forget(uuid.uuid4(), path) == (0, 0)
    # Not rewritten: the maintenance service may be appending to it.
    assert path.read_text() == content
    assert path.stat().st_ino == inode
    assert journal.forget(subject, tmp_path / "missing.jsonl") == (0, 0)


# ---- replay after a restore ----------------------------------------------------------
def test_a_journaled_job_that_went_with_its_account_counts_once(
    create_user, create_job, fake_minio
):
    # The owner deleted the job, later the account was erased; a restore brought
    # back both. Erasing the account takes the job along.
    user = create_user()
    job = create_job(user, status=JobStatus.succeeded)
    journal.merge([_entry("user", user.id), _entry("job", job.id)])

    result = journal.replay()

    assert (result.accounts, result.jobs) == (1, 1)
    assert (result.accounts_erased, result.jobs_deleted, result.failed) == (1, 0, 0)
    assert result.complete and result.problems == []
    assert not _exists(User, user.id) and not _exists(Job, job.id)
    assert _replayed() == [
        {"accounts_erased": 1, "accounts_pending": 0, "jobs_deleted": 0, "failed": 0}
    ]


def test_a_restored_queued_job_is_stopped_before_it_goes(
    create_user, create_job, fake_minio, fake_celery
):
    owner = create_user()
    job = create_job(owner, status=JobStatus.queued)
    journal.merge([_entry("job", job.id)])

    result = journal.replay()

    assert result.jobs_deleted == 1 and result.complete
    # Its message may still wait in the broker: revoked, and flagged for a worker.
    assert fake_celery.revoked == [job.id_str]
    assert sync_control_redis().exists(f"cancel:{job.id_str}") == 1
    assert not _exists(Job, job.id)
    assert _exists(User, owner.id)


class _DownRedis:
    def set(self, *args, **kwargs):
        raise RedisConnectionError("Connection refused")


def test_a_restored_job_goes_even_when_it_cannot_be_stopped(
    create_user, create_job, fake_minio, monkeypatch
):
    owner = create_user()
    job = create_job(owner, status=JobStatus.running)
    journal.merge([_entry("job", job.id)])
    log = record_log(monkeypatch, journal)
    # The cancel flag cannot be set: Redis is down.
    monkeypatch.setattr(redis_client, "sync_control_redis", lambda: _DownRedis())

    result = journal.replay()

    assert result.jobs_deleted == 1 and result.failed == 0
    assert not _exists(Job, job.id)
    assert ("warning", "erasure_replay_cancel_failed", {"error": "ConnectionError"}) in log.calls


def test_jobs_whose_objects_cannot_be_deleted_stay_and_are_reported(
    create_user, create_job, fake_minio, monkeypatch
):
    owner = create_user()
    unavailable = create_job(owner, status=JobStatus.succeeded)
    broken = create_job(owner, status=JobStatus.succeeded)
    fine = create_job(owner, status=JobStatus.succeeded)
    for job in (unavailable, broken, fine):
        fake_minio.put_object(TRANSCRIPTS, f"transcripts/{owner.id}/{job.id}/result.txt")
    fake_minio.fail_prefixes.add(f"transcripts/{owner.id}/{unavailable.id}/")
    real_remove = minio_client.remove_prefix_strict

    def remove_prefix_strict(bucket, prefix):
        if prefix == f"transcripts/{owner.id}/{broken.id}/":
            raise PermissionError("bucket policy changed")
        return real_remove(bucket, prefix)

    monkeypatch.setattr(minio_client, "remove_prefix_strict", remove_prefix_strict)
    journal.merge([_entry("job", j.id) for j in (unavailable, broken, fine)])

    result = journal.replay()

    assert (result.jobs, result.jobs_deleted, result.failed) == (3, 1, 2)
    assert not result.complete
    assert sorted(result.problems) == sorted(
        [
            f"job {unavailable.id}: object storage error",
            f"job {broken.id}: PermissionError",
        ]
    )
    assert _exists(Job, unavailable.id) and _exists(Job, broken.id)
    assert not _exists(Job, fine.id)
    assert fake_minio.keys(TRANSCRIPTS, f"transcripts/{owner.id}/{unavailable.id}/")
    assert _replayed()[0]["failed"] == 2

    # Once the storage is back, the next replay finishes them.
    fake_minio.fail_prefixes.clear()
    monkeypatch.setattr(minio_client, "remove_prefix_strict", real_remove)
    again = journal.replay()
    assert (again.jobs_deleted, again.failed) == (2, 0)


def test_an_account_erased_by_someone_else_during_the_replay_is_skipped(
    create_user, fake_minio, monkeypatch
):
    user = create_user()
    journal.merge([_entry("user", user.id)])
    real_request = erasure.request_user_erasure

    def request_after_an_admin(user_id, **kwargs):
        # Meanwhile an admin erased the account, in another process.
        real_request(user_id, by="admin")
        assert erasure.finish_user_erasure(user_id).done
        return real_request(user_id, **kwargs)

    monkeypatch.setattr(erasure, "request_user_erasure", request_after_an_admin)

    result = journal.replay()

    assert result.accounts == 1
    assert (result.accounts_erased, result.accounts_pending, result.failed) == (0, 0, 0)
    assert result.complete and result.problems == []
    assert not _exists(User, user.id)


def test_an_account_that_cannot_be_erased_is_reported_and_stays_locked_out(
    create_user, fake_minio, monkeypatch
):
    user = create_user()
    journal.merge([_entry("user", user.id)])

    def broken_sessions(user_id: str) -> None:
        raise KeyError("session index in an unexpected state")

    monkeypatch.setattr(erasure, "destroy_all_user_sessions_sync", broken_sessions)

    result = journal.replay()

    assert (result.accounts_erased, result.failed) == (0, 1)
    assert result.problems == [f"account {user.id}: KeyError"]
    # Phase 1 holds: the maintenance service finishes the erasure later.
    with SyncSessionLocal() as db:
        row = db.get(User, user.id)
        assert row.disabled and row.deletion_requested_by == "restore"
    assert _replayed() == [
        {"accounts_erased": 0, "accounts_pending": 0, "jobs_deleted": 0, "failed": 1}
    ]
