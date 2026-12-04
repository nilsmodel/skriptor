"""Erasure journal: which accounts and jobs were deleted, so they can be deleted
again after a database restore (decision D14, T87-16).

A restored dump brings back every account and job deleted after the dump was
taken, with e-mail addresses, filenames and audit references. The journal
records each such deletion as a UUID only (no address, no filename):

- table ``erasure_journal``, written in the same transaction as the deletion
  (phase 2 of an account erasure, a job deleted by its owner or an admin, the
  retention steps that delete jobs), never best-effort: no deletion without its
  entry. Not part of the audit log, so audit retention never prunes it;
- a JSON-lines file outside the database (``ERASURE_JOURNAL_DIR``; in compose
  the volume ``erasurejournal`` of the maintenance service, which the backup
  service also copies next to its backup sets). The maintenance service appends new
  entries at every poll (``mirror``). A restore replaces the table with the
  dump's copy; the file keeps what happened after the dump.

``replay`` (``python -m app.manage erasure-journal replay``) merges the file and
any export into the table and deletes again every journaled account or job
that exists: UUIDs are random, so an existing one came back from a backup. It
is never automatic, because an operator may restore a dump precisely to undo a
deletion; the maintenance service only warns when it finds such subjects.

Entries are kept as long as a backup set from before them is, as a rule, still
kept (``BACKUP_KEEP`` x ``BACKUP_INTERVAL_SECONDS`` plus 7 days, or
``ERASURE_JOURNAL_DAYS``); then table rows and file lines go (``prune``). An
older set (kept while a part of the backups kept failing, or copied elsewhere)
is not covered; ``restore-probe`` warns about it.
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Literal

from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import aliased

from app.config import settings
from app.db import SyncSessionLocal
from app.logging_config import get_logger
from app.models import ErasureJournal, Job, JobStatus, User

log = get_logger("privacy.journal")

Kind = Literal["user", "job"]
KINDS: tuple[Kind, ...] = ("user", "job")
FILE_NAME = "erasure-journal.jsonl"
# Rows appended to the file per batch.
_MIRROR_BATCH = 1000
# Existence checks per query.
_CHUNK = 1000
_TERMINAL = (JobStatus.succeeded, JobStatus.failed, JobStatus.canceled)


@dataclass(frozen=True)
class Entry:
    kind: Kind
    subject_id: uuid.UUID
    ts: datetime


def entry_statement(kind: Kind, subject_id: uuid.UUID | str):
    """The journal insert for the caller's own transaction (sync or async session).
    Idempotent: a subject deleted again (replay) keeps its first entry."""
    return (
        pg_insert(ErasureJournal)
        .values(kind=kind, subject_id=uuid.UUID(str(subject_id)))
        .on_conflict_do_nothing(constraint="uq_erasure_journal_subject")
    )


# ---- The file ---------------------------------------------------------------------
def journal_file() -> Path | None:
    """The journal file of this process, if ``ERASURE_JOURNAL_DIR`` is set."""
    return Path(settings.erasure_journal_dir) / FILE_NAME if settings.erasure_journal_dir else None


def to_line(entry: Entry) -> str:
    return json.dumps(
        {"ts": entry.ts.isoformat(), "kind": entry.kind, "id": str(entry.subject_id)},
        separators=(",", ":"),
    )


def _parse(line: str) -> Entry | None:
    try:
        raw = json.loads(line)
        kind = raw["kind"]
        ts = datetime.fromisoformat(raw["ts"])
        subject = uuid.UUID(raw["id"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if kind not in KINDS:
        return None
    return Entry(kind=kind, subject_id=subject, ts=ts if ts.tzinfo else ts.replace(tzinfo=UTC))


def parse_lines(lines: Iterable[str]) -> tuple[list[Entry], int]:
    """Entries of a journal file or export, without duplicates (the earliest time
    wins), and the number of lines that were not entries. A line cut off by a
    copy taken while the service appended is one of those."""
    found: dict[tuple[str, uuid.UUID], Entry] = {}
    bad = 0
    for line in lines:
        line = line.strip()
        if not line:
            continue
        entry = _parse(line)
        if entry is None:
            bad += 1
            continue
        key = (entry.kind, entry.subject_id)
        if key not in found or entry.ts < found[key].ts:
            found[key] = entry
    return sorted(found.values(), key=lambda e: e.ts), bad


def read_entries(source: Path | IO[str]) -> tuple[list[Entry], int]:
    if isinstance(source, Path):
        with source.open(encoding="utf-8") as f:
            return parse_lines(f)
    return parse_lines(source)


def _open_append(path: Path) -> IO[str]:
    # Readable for the backup service (root), not for everybody.
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
    return os.fdopen(fd, "a", encoding="utf-8")


def _rewrite(path: Path, entries: list[Entry]) -> None:
    """Replace the file atomically (same directory, fsync, rename)."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".erasure-journal-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for entry in entries:
                f.write(to_line(entry) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o640)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# ---- Maintenance: mirror and prune ------------------------------------------------
def mirror(path: Path | None = None) -> int:
    """Append the entries not yet in the file, then mark them. A crash between
    the two appends them again later: duplicates are harmless (``parse_lines``
    drops them, ``prune`` rewrites without them). Returns the number written."""
    path = path or journal_file()
    if path is None:
        return 0
    if not path.exists():
        # The volume was lost or recreated (new host, ``down -v``, pruned): write
        # every entry again, not only the new ones, since replaying the file is
        # what a later loss of pgdata relies on.
        with SyncSessionLocal() as db:
            again = db.execute(
                update(ErasureJournal)
                .where(ErasureJournal.mirrored_at.is_not(None))
                .values(mirrored_at=None)
            ).rowcount
            db.commit()
        if again:
            log.warning("erasure_journal_file_recreated", entries=again)
    written = 0
    while True:
        with SyncSessionLocal() as db:
            rows = db.execute(
                select(
                    ErasureJournal.id,
                    ErasureJournal.kind,
                    ErasureJournal.subject_id,
                    ErasureJournal.ts,
                )
                .where(ErasureJournal.mirrored_at.is_(None))
                .order_by(ErasureJournal.id)
                .limit(_MIRROR_BATCH)
            ).all()
            if not rows:
                return written
            with _open_append(path) as f:
                for row in rows:
                    f.write(to_line(Entry(kind=row.kind, subject_id=row.subject_id, ts=row.ts)))
                    f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            db.execute(
                update(ErasureJournal)
                .where(ErasureJournal.id.in_([r.id for r in rows]))
                .values(mirrored_at=func.now())
            )
            db.commit()
        written += len(rows)
        if len(rows) < _MIRROR_BATCH:
            return written


def prune(path: Path | None = None, *, now: datetime | None = None) -> tuple[int, int]:
    """Forget entries older than the journal period: table rows (only those
    already in the file, when there is one) and file lines; the file is also
    rewritten without duplicates. Returns (rows, lines) removed."""
    path = path or journal_file()
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=settings.erasure_journal_keep_days)
    with SyncSessionLocal() as db:
        stmt = delete(ErasureJournal).where(ErasureJournal.ts < cutoff)
        if path is not None:
            stmt = stmt.where(ErasureJournal.mirrored_at.is_not(None))
        rows = db.execute(stmt).rowcount
        db.commit()
    lines = 0
    if path is not None and path.exists():
        with path.open(encoding="utf-8") as f:
            total = sum(1 for line in f if line.strip())
        entries, _bad = read_entries(path)
        keep = [e for e in entries if e.ts >= cutoff]
        if len(keep) != total:
            _rewrite(path, keep)
            lines = total - len(keep)
    return rows, lines


def maintenance_tick(*, prune_now: bool) -> None:
    """Called by the maintenance service at every poll: mirror, and once a day
    prune and look for subjects that came back. Never raises."""
    try:
        written = mirror()
        if written:
            log.info("erasure_journal_mirrored", entries=written)
    except Exception as exc:  # noqa: BLE001 — the loop must survive; retried next poll
        log.error("erasure_journal_mirror_failed", error=type(exc).__name__)
    if not prune_now:
        return
    try:
        rows, lines = prune()
        if rows or lines:
            log.info("erasure_journal_pruned", rows=rows, lines=lines)
        warn_if_resurrected()
    except Exception as exc:  # noqa: BLE001
        log.error("erasure_journal_prune_failed", error=type(exc).__name__)


# ---- Export, merge, replay ----------------------------------------------------------
def export_entries() -> list[Entry]:
    """The table's entries, oldest first (``erasure-journal export``)."""
    with SyncSessionLocal() as db:
        rows = db.execute(
            select(ErasureJournal.kind, ErasureJournal.subject_id, ErasureJournal.ts).order_by(
                ErasureJournal.ts, ErasureJournal.id
            )
        ).all()
    return [Entry(kind=r.kind, subject_id=r.subject_id, ts=r.ts) for r in rows]


def merge(entries: list[Entry], *, mirrored: bool = False) -> int:
    """Insert entries the table does not have (after a restore it has only the
    dump's). ``mirrored``: they came from this service's own file. Returns the
    number added."""
    added = 0
    for start in range(0, len(entries), _CHUNK):
        chunk = entries[start : start + _CHUNK]
        with SyncSessionLocal() as db:
            added += db.execute(
                pg_insert(ErasureJournal)
                .values(
                    [
                        {
                            "kind": e.kind,
                            "subject_id": e.subject_id,
                            "ts": e.ts,
                            "mirrored_at": func.now() if mirrored else None,
                        }
                        for e in chunk
                    ]
                )
                .on_conflict_do_nothing(constraint="uq_erasure_journal_subject")
            ).rowcount
            db.commit()
    return added


def _existing(model: type[User] | type[Job], ids: list[uuid.UUID]) -> list[uuid.UUID]:
    found: list[uuid.UUID] = []
    for start in range(0, len(ids), _CHUNK):
        chunk = ids[start : start + _CHUNK]
        with SyncSessionLocal() as db:
            found += db.execute(select(model.id).where(model.id.in_(chunk))).scalars().all()
    return found


def resurrected(entries: list[Entry] | None = None) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    """(accounts, jobs) that the journal says were deleted but exist: they came
    back with a restored backup. Default: the table's entries."""
    entries = export_entries() if entries is None else entries
    users = [e.subject_id for e in entries if e.kind == "user"]
    jobs = [e.subject_id for e in entries if e.kind == "job"]
    return _existing(User, users), _existing(Job, jobs)


def warn_if_resurrected() -> int:
    """Log a warning when the journal file names accounts or jobs that exist
    (a restore happened and the replay has not run yet). Returns their number."""
    path = journal_file()
    entries = export_entries()
    if path is not None and path.exists():
        entries = entries + read_entries(path)[0]
    users, jobs = resurrected(entries)
    if users or jobs:
        log.warning(
            "erasure_journal_replay_needed",
            accounts=len(users),
            jobs=len(jobs),
            hint="python -m app.manage erasure-journal replay",
        )
    return len(users) + len(jobs)


@dataclass
class ReplayResult:
    accounts: int = 0  # found again (dry run: would be erased)
    jobs: int = 0
    accounts_erased: int = 0
    accounts_pending: int = 0  # phase 1 done; finished by the maintenance service
    jobs_deleted: int = 0
    failed: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.failed == 0 and self.accounts_pending == 0


def _delete_job(job_id: uuid.UUID) -> Literal["deleted", "gone", "storage"]:
    """Delete a job that came back: objects first, then the row with its journal
    entry. "gone": it went with its account meanwhile; "storage": the object
    storage failed and the row stays."""
    from app.privacy import erasure
    from app.redis_client import request_cancel_sync
    from app.storage import minio_client
    from app.transcription.celery_app import celery_app

    with SyncSessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            return "gone"
        user_id, input_key, status = job.user_id, job.input_key, job.status
        other = aliased(Job)
        shared = db.execute(
            select(
                exists().where(
                    other.input_key == input_key, other.user_id == user_id, other.id != job_id
                )
            )
        ).scalar_one()
    if status not in _TERMINAL:
        # A restored "queued" job may still have its message in the broker.
        try:
            request_cancel_sync(str(job_id))
            celery_app.control.revoke(str(job_id))
        except Exception as exc:  # noqa: BLE001 — best effort; the row goes anyway
            log.warning("erasure_replay_cancel_failed", error=type(exc).__name__)
    try:
        erasure.remove_job_objects(user_id, job_id, input_key, keep_media=shared)
    except minio_client.StorageError:
        return "storage"
    with SyncSessionLocal() as db:
        n = db.execute(delete(Job).where(Job.id == job_id)).rowcount  # artifacts cascade
        db.execute(entry_statement("job", job_id))
        db.commit()
    return "deleted" if n else "gone"


def replay(*, dry_run: bool = False) -> ReplayResult:
    """Delete again every journaled account and job that exists (call ``merge``
    first with the file and exports). Accounts go through the normal two-phase
    erasure (``by: restore``); one with a running job is finished later by the
    maintenance service. Audited as ``erasure_replayed`` (counts only)."""
    from app.audit import ERASURE_REPLAYED, audit_row, log_audit
    from app.privacy import erasure

    users, jobs = resurrected()
    result = ReplayResult(accounts=len(users), jobs=len(jobs))
    if dry_run or not (users or jobs):
        return result

    for user_id in users:
        try:
            erasure.request_user_erasure(user_id, by="restore")
            done = erasure.finish_user_erasure(user_id)
        except erasure.LastActiveAdmin:
            result.failed += 1
            result.problems.append(f"account {user_id}: the last enabled admin")
            continue
        except erasure.UserNotFound:
            continue
        except Exception as exc:  # noqa: BLE001 — one account must not stop the others
            result.failed += 1
            result.problems.append(f"account {user_id}: {type(exc).__name__}")
            continue
        if done.done:
            result.accounts_erased += 1
        else:
            result.accounts_pending += 1
            result.problems.append(f"account {user_id}: pending ({done.reason})")

    for job_id in jobs:
        try:
            outcome = _delete_job(job_id)
        except Exception as exc:  # noqa: BLE001
            result.failed += 1
            result.problems.append(f"job {job_id}: {type(exc).__name__}")
            continue
        if outcome == "deleted":
            result.jobs_deleted += 1
        elif outcome == "storage":
            result.failed += 1
            result.problems.append(f"job {job_id}: object storage error")

    detail = {
        "accounts_erased": result.accounts_erased,
        "accounts_pending": result.accounts_pending,
        "jobs_deleted": result.jobs_deleted,
        "failed": result.failed,
    }
    with SyncSessionLocal() as db:
        db.add(audit_row(event_type=ERASURE_REPLAYED, detail=detail))
        db.commit()
    log_audit(ERASURE_REPLAYED, detail=detail)
    return result


def iter_lines(entries: Iterable[Entry]) -> Iterator[str]:
    for entry in entries:
        yield to_line(entry) + "\n"


def forget(subject_id: uuid.UUID, path: Path | None = None) -> tuple[int, int]:
    """Remove one subject from the journal, table and file, so no replay deletes it
    again: for a dump restored on purpose to undo that deletion. Run it while the
    maintenance service is stopped (it appends to and rewrites the same file).
    Returns (rows, lines) removed."""
    path = path or journal_file()
    with SyncSessionLocal() as db:
        rows = db.execute(
            delete(ErasureJournal).where(ErasureJournal.subject_id == subject_id)
        ).rowcount
        db.commit()
    lines = 0
    if path is not None and path.exists():
        with path.open(encoding="utf-8") as f:
            total = sum(1 for line in f if line.strip())
        entries, _bad = read_entries(path)
        keep = [e for e in entries if e.subject_id != subject_id]
        if len(keep) != total:
            _rewrite(path, keep)
            lines = total - len(keep)
    return rows, lines
