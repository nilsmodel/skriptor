"""Management CLI, operations (app/manage.py): a retention run stopped by its time
budget, the erasure-journal export to stdout and the messages of a replay
(unreadable lines, a missing journal file, no journal at all, pending erasures),
and stuck-jobs --fail racing a worker."""

from __future__ import annotations

import functools
import uuid
from datetime import UTC, datetime, timedelta

from redis.lock import Lock
from sqlalchemy import select

from app.config import settings
from app.db import SyncSessionLocal
from app.manage import main as manage
from app.models import Job, JobStatus, RetentionRun, User
from app.privacy import erasure, journal, retention
from app.redis_client import sync_control_redis
from app.transcription.lease import lease_key

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _entry(kind: str, subject: uuid.UUID) -> journal.Entry:
    return journal.Entry(kind=kind, subject_id=subject, ts=T0)


def _exists(model, subject_id) -> bool:
    with SyncSessionLocal() as db:
        return db.get(model, subject_id) is not None


# ---- retention ----------------------------------------------------------------------------
def test_retention_run_reports_a_run_stopped_by_its_time_budget(monkeypatch, capsys):
    real_run = retention.run_retention
    monkeypatch.setattr(
        retention, "run_retention", functools.partial(real_run, budget=timedelta(0))
    )
    assert manage(["retention", "run"]) == 0
    assert "Stopped at the time budget; the next run continues." in capsys.readouterr().out
    with SyncSessionLocal() as db:
        (run,) = db.execute(select(RetentionRun)).scalars().all()
    assert run.trigger == "cli" and run.counts["incomplete"] is True

    monkeypatch.setattr(retention, "run_retention", real_run)
    assert manage(["retention", "run"]) == 0
    assert "Stopped at the time budget" not in capsys.readouterr().out


# ---- erasure journal ------------------------------------------------------------------------
def test_journal_export_writes_to_stdout_by_default(create_user, capsys):
    user = create_user()
    assert erasure.erase_user(user.id, by="admin").done
    capsys.readouterr()  # the erasure's own log lines
    for argv in (["erasure-journal", "export"], ["erasure-journal", "export", "--output", "-"]):
        assert manage(argv) == 0
        captured = capsys.readouterr()
        entries, bad = journal.parse_lines(captured.out.splitlines())
        assert bad == 0 and [(e.kind, e.subject_id) for e in entries] == [("user", user.id)]
        assert "Exported 1 erasure journal entries" in captured.err


def test_replay_skips_and_reports_unreadable_lines(tmp_path, monkeypatch, create_user, capsys):
    monkeypatch.setattr(settings, "erasure_journal_dir", str(tmp_path))
    from_file, from_export = create_user(), create_user()  # restored by a dump
    own = tmp_path / journal.FILE_NAME
    own.write_text(journal.to_line(_entry("user", from_file.id)) + '\nnot json\n{"kind": "user"\n')
    export = tmp_path / "export.jsonl"
    export.write_text(journal.to_line(_entry("user", from_export.id)) + "\n[]\n")

    assert manage(["erasure-journal", "replay", "--file", str(export)]) == 0
    captured = capsys.readouterr()
    assert f"{own}: skipped 2 unreadable line(s)" in captured.err
    assert f"{export}: skipped 1 unreadable line(s)" in captured.err
    assert "Erased 2 account(s) (0 pending)" in captured.out
    assert not _exists(User, from_file.id) and not _exists(User, from_export.id)


def test_replay_names_a_missing_journal_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(settings, "erasure_journal_dir", str(tmp_path))
    assert manage(["erasure-journal", "replay"]) == 0
    captured = capsys.readouterr()
    assert f"No journal file at {tmp_path / journal.FILE_NAME}" in captured.err
    assert "ERASURE_JOURNAL_DIR is not set" not in captured.err
    assert "Found again: 0 account(s), 0 job(s)." in captured.out


def test_replay_reports_pending_erasures_and_fails(create_user, create_job, monkeypatch, capsys):
    # As in a container without ERASURE_JOURNAL_DIR, whatever this shell has set.
    monkeypatch.setattr(settings, "erasure_journal_dir", "")
    user = create_user()
    create_job(user, status=JobStatus.running)  # its erasure waits for the job
    journal.merge([_entry("user", user.id)])

    assert manage(["erasure-journal", "replay"]) == 1
    captured = capsys.readouterr()
    # Without ERASURE_JOURNAL_DIR and --file only the database's entries count.
    assert "Note: ERASURE_JOURNAL_DIR is not set here" in captured.err
    assert f"  account {user.id}: pending (active_jobs)" in captured.err
    assert "Erased 0 account(s) (1 pending)" in captured.out
    assert "Pending erasures wait for a running job" in captured.out
    assert _exists(User, user.id)


# ---- stuck jobs -------------------------------------------------------------------------------
def _hook_lease_acquire(monkeypatch, before) -> None:
    """Run ``before`` right before the CLI takes a job's lease (a worker racing it)."""
    real_acquire = Lock.acquire

    def acquire(self, *args, **kwargs):
        before()
        return real_acquire(self, *args, **kwargs)

    monkeypatch.setattr(Lock, "acquire", acquire)


def test_stuck_job_a_worker_just_took_is_left_alone(create_user, create_job, monkeypatch, capsys):
    job = create_job(create_user(), status=JobStatus.running)
    r = sync_control_redis()
    _hook_lease_acquire(monkeypatch, lambda: r.set(lease_key(job.id_str), "worker-2", ex=60))

    assert manage(["stuck-jobs", "--fail"]) == 0
    assert "Marked 0 stuck job(s) failed" in capsys.readouterr().out
    with SyncSessionLocal() as db:
        assert db.get(Job, job.id).status == JobStatus.running
    assert r.get(lease_key(job.id_str)) == "worker-2"  # the worker's lease stays


def test_stuck_job_that_finished_meanwhile_is_not_failed(
    create_user, create_job, monkeypatch, capsys
):
    job = create_job(create_user(), status=JobStatus.running)

    def finish() -> None:
        with SyncSessionLocal() as db:
            db.get(Job, job.id).status = JobStatus.succeeded
            db.commit()

    _hook_lease_acquire(monkeypatch, finish)
    assert manage(["stuck-jobs", "--fail"]) == 0
    assert "Marked 0 stuck job(s) failed" in capsys.readouterr().out
    with SyncSessionLocal() as db:
        row = db.get(Job, job.id)
        assert (row.status, row.error) == (JobStatus.succeeded, None)
    assert sync_control_redis().get(lease_key(job.id_str)) is None  # released again
