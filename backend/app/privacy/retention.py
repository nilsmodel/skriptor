"""Retention engine: one run applies the retention policy (app/privacy/policy.py).

The maintenance service (app/maintenance.py) starts a run on a schedule and when
an admin asks for one; ``python -m app.manage retention run`` starts one by hand.
One run at a time: a run holds a Postgres advisory lock and is skipped while
another process holds it.

Steps, in the order a run takes them. "always" steps run in every retention
mode; the time-based steps delete in mode ``on``, only count in ``dry_run`` and
are skipped in ``off``:

======================  ==========  =============================================
count key               runs        effect
======================  ==========  =============================================
stale_jobs              always      jobs that no worker will finish are failed
erasures_finished       always      pending account erasures are finished
accounts                time-based  accounts without a sign-in are erased
audit_deleted           time-based  audit rows are deleted
audit_network_stripped  time-based  IP, user agent and request id leave audit rows
totp_cleared            time-based  TOTP secrets never confirmed are cleared
media                   time-based  source media of finished jobs
transcripts             time-based  transcripts of succeeded jobs, and the filename
job_records             time-based  entries of succeeded jobs
failed_job_records      time-based  entries of failed and canceled jobs
orphan_uploads,         always      stored objects that no account or job refers to
orphan_transcripts                  (older than a day); held back when the database
                                    looks empty or lost (see ``orphans``)
lifecycle               always      the bucket lifecycle rules; none outside "on"
======================  ==========  =============================================

Why some steps run in every mode: an erasure (an admin or a user deleted an
account or a job) is explicit, not time-based, and the objects it could not
remove at once must still go. A job stuck unfinished is not data to retain but
a job no worker will ever pick up; ending it deletes nothing.

Rules every step keeps:

- Data of a job that is not finished is never touched. Jobs stuck unfinished are
  failed first (``stale_jobs``), which bounds how long a job can stay unfinished
  (``job_max_lifetime``); the bucket lifecycle rule for uploads is longer than
  that bound (``upload_lifecycle_min_days``).
- Objects first, then the database: a row changes only after its objects are
  gone. A storage error keeps the row, is counted under ``errors`` and the item is
  tried again on the next run. A missing object counts as deleted.
- Candidates are selected without locks; the storage work runs without a
  transaction; the row is then locked (``SKIP LOCKED``), checked again against
  the same criteria and changed. A row another transaction holds is left for
  the next run.
- A run stops after ``RUN_BUDGET`` or when asked to (SIGTERM), between two
  items, and the next run continues: purged rows no longer match.
- Cutoffs come from the database clock at the start of the run.
- The run log (``retention_runs``) and the ``retention_run`` audit event carry
  counts and fixed English error strings only: never keys, filenames or e-mail
  addresses. Errors are logged with their type only (SQL errors may carry
  parameters).
"""

from __future__ import annotations

import math
import re
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import (
    ColumnElement,
    Select,
    String,
    bindparam,
    delete,
    exists,
    func,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session, aliased

from app.audit import RETENTION_RUN, audit_row, log_audit
from app.config import settings
from app.db import SyncSessionLocal, sync_engine
from app.logging_config import get_logger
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
from app.privacy import erasure, journal, policy
from app.runtime_settings import ROW_ID, effective_retention, get_row_sync
from app.storage import minio_client
from app.transcription.celery_app import MAX_DELIVERIES

log = get_logger("privacy.retention")

Trigger = Literal["schedule", "manual", "cli"]

TERMINAL = (JobStatus.succeeded, JobStatus.failed, JobStatus.canceled)
UNFINISHED = (JobStatus.pending, JobStatus.queued, JobStatus.running)

# ---- Fixed values (not admin settings) ------------------------------------------
# Objects younger than this are never treated as orphans: an upload is PUT before
# its job exists (upload URLs live UPLOAD_URL_TTL, 1 h by default), and a worker
# uploads transcripts just before it records them.
ORPHAN_GRACE = timedelta(hours=24)
# Source media is deleted this long after its job finished (delete on completion).
MEDIA_COMPLETION_GRACE = timedelta(minutes=10)
# A TOTP secret not confirmed within this time is cleared.
TOTP_SETUP_GRACE = timedelta(days=1)
# Stale jobs. "pending" lives only between two statements of POST /jobs: after an
# hour the job was never enqueued. A "queued" job waits for a free worker, which
# may take long with a single GPU, but not a week: its broker message is lost
# (the broker was down when the job was enqueued).
PENDING_STALE_AFTER = timedelta(hours=1)
QUEUED_STALE_AFTER = timedelta(days=7)
# Time budget of one run; the next run continues.
RUN_BUDGET = timedelta(minutes=10)
# Run log: runs that changed nothing and had no error (previews included) are
# kept a week; the others at least MIN_RUN_HISTORY_DAYS, or as long as the audit
# log when that is longer (forever while the audit log is kept forever).
QUIET_RUN_KEEP = timedelta(days=7)
MIN_RUN_HISTORY_DAYS = 90
# Accounts erased per run at most (each one is several storage calls).
_MAX_ERASURES_PER_RUN = 1000
# Objects without a job are held back, not deleted, when more than this share of
# a bucket's objects (and at least ORPHAN_HOLD_MIN of them) has no job: then the
# database is more likely lost, re-initialised or restored from an older dump
# than the objects orphaned. ``retention run --force-orphans`` deletes them.
ORPHAN_HOLD_SHARE = 0.2
ORPHAN_HOLD_MIN = 20

# Shown to the job's owner (fixed German text, like the worker's errors).
STALE_JOB_ERROR = (
    "Der Auftrag wurde nicht rechtzeitig verarbeitet und deshalb beendet. Bitte erneut starten."
)

_LOCK_NAME = "skriptor:retention"
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# Object keys as the app writes them: uploads/<user>/<upload>/<file>,
# transcripts/<user>/<job>/<file>. Other keys are never touched.
_UPLOAD_KEY = re.compile(rf"uploads/(?P<user>{_UUID})/(?P<upload>{_UUID})/[^/]+")
_TRANSCRIPT_KEY = re.compile(rf"transcripts/(?P<user>{_UUID})/(?P<job>{_UUID})/[^/]+")

_DAY = timedelta(days=1)


def running_stale_after() -> timedelta:
    """A job "running" longer than this has no worker any more: Celery kills a
    task at its hard time limit, and every delivery restarts the clock
    (``started_at``). Same bound as the erasure uses (app/privacy/erasure.py)."""
    return erasure.abandoned_after()


def job_max_lifetime() -> timedelta:
    """The longest a job stays unfinished, from its creation: a week in the queue,
    then each delivery at most until it counts as stale. Older unfinished jobs
    are failed whatever their state."""
    return QUEUED_STALE_AFTER + MAX_DELIVERIES * running_stale_after()


def upload_lifecycle_min_days(interval_seconds: int | None = None) -> int:
    """The shortest expiry of the uploads lifecycle rule: longer than an upload
    can wait for its job (``ORPHAN_GRACE``) plus the longest a job stays
    unfinished, plus two run intervals (a stale job is failed at the next run).
    So the lifecycle never deletes the source media of a job that is not finished
    while the maintenance service runs."""
    interval = timedelta(seconds=interval_seconds or settings.retention_interval_seconds)
    span = ORPHAN_GRACE + job_max_lifetime() + 2 * (interval + RUN_BUDGET)
    return math.ceil(span / _DAY) + 1


# ---- Selection (shared by preview and the runs) ------------------------------------
_job_end = func.coalesce(Job.finished_at, Job.updated_at)


def _days(n: int) -> timedelta:
    return timedelta(days=n)


def _stale_jobs(now: datetime) -> list[ColumnElement[bool]]:
    return [
        Job.status.in_(UNFINISHED),
        or_(
            (Job.status == JobStatus.pending) & (Job.created_at < now - PENDING_STALE_AFTER),
            (Job.status == JobStatus.queued) & (Job.created_at < now - QUEUED_STALE_AFTER),
            (Job.status == JobStatus.running)
            & (func.coalesce(Job.started_at, Job.updated_at) < now - running_stale_after()),
            Job.created_at < now - job_max_lifetime(),
        ),
    ]


def _pending_erasures() -> list[ColumnElement[bool]]:
    return [User.deletion_requested_at.is_not(None)]


def _inactive_accounts(p: policy.RetentionPolicy, now: datetime) -> list[ColumnElement[bool]]:
    if not p.inactive_account_days:
        return []
    # Never admins, never disabled accounts (an admin may have disabled one to keep
    # its data), never an account already being erased.
    return [
        User.app_role == AppRole.user,
        User.disabled.is_(False),
        User.deletion_requested_at.is_(None),
        User.last_activity_at < now - _days(p.inactive_account_days),
    ]


def _unfinished_user_of(input_key: Any) -> ColumnElement[bool]:
    other = aliased(Job)
    return exists().where(other.input_key == input_key, other.status.in_(UNFINISHED))


def _media(p: policy.RetentionPolicy, now: datetime) -> list[ColumnElement[bool]]:
    due = []
    if p.media_delete_on_completion:
        due.append(_job_end < now - MEDIA_COMPLETION_GRACE)
    if p.media_max_days:
        due.append(Job.created_at < now - _days(p.media_max_days))
    if not due:
        return []
    return [
        Job.status.in_(TERMINAL),
        Job.media_purged_at.is_(None),
        or_(*due),
        # Never the upload of a job that still needs it (several jobs may share one).
        ~_unfinished_user_of(Job.input_key),
    ]


def _transcripts(p: policy.RetentionPolicy, now: datetime) -> list[ColumnElement[bool]]:
    if not p.transcript_days:
        return []
    return [
        Job.status == JobStatus.succeeded,
        Job.artifacts_purged_at.is_(None),
        _job_end < now - _days(p.transcript_days),
    ]


def _job_records(p: policy.RetentionPolicy, now: datetime) -> list[ColumnElement[bool]]:
    if not p.job_days:
        return []
    return [Job.status == JobStatus.succeeded, _job_end < now - _days(p.job_days)]


def _failed_job_records(p: policy.RetentionPolicy, now: datetime) -> list[ColumnElement[bool]]:
    if not p.failed_job_days:
        return []
    return [
        Job.status.in_((JobStatus.failed, JobStatus.canceled)),
        _job_end < now - _days(p.failed_job_days),
    ]


def _audit_network(p: policy.RetentionPolicy, now: datetime) -> list[ColumnElement[bool]]:
    if not p.audit_network_days:
        return []
    criteria = [
        AuditEvent.ts < now - _days(p.audit_network_days),
        or_(
            AuditEvent.source_ip.is_not(None),
            AuditEvent.user_agent.is_not(None),
            AuditEvent.correlation_id.is_not(None),
        ),
    ]
    if p.audit_days:
        # Rows due for deletion are deleted, not stripped first (and not counted twice).
        criteria.append(AuditEvent.ts >= now - _days(p.audit_days))
    return criteria


def _audit(p: policy.RetentionPolicy, now: datetime) -> list[ColumnElement[bool]]:
    if not p.audit_days:
        return []
    return [AuditEvent.ts < now - _days(p.audit_days)]


def _totp_setups(now: datetime) -> list[ColumnElement[bool]]:
    return [
        User.totp_enabled.is_(False),
        User.totp_secret_enc.is_not(None),
        User.totp_setup_at < now - TOTP_SETUP_GRACE,
    ]


def _count(db: Session, entity: Any, criteria: list[ColumnElement[bool]]) -> int:
    if not criteria:
        return 0
    return int(db.execute(select(func.count()).select_from(entity).where(*criteria)).scalar_one())


def _bytes_of(db: Session, jobs: Any) -> int:
    # SUM(bigint) is numeric in Postgres: a Decimal in Python.
    return int(
        db.execute(
            select(func.coalesce(func.sum(TranscriptArtifact.bytes), 0)).where(
                TranscriptArtifact.job_id.in_(jobs)
            )
        ).scalar_one()
    )


def _transcript_bytes(db: Session, criteria: list[ColumnElement[bool]]) -> int:
    if not criteria:
        return 0
    return _bytes_of(db, select(Job.id).where(*criteria))


def _time_based_counts(db: Session, p: policy.RetentionPolicy, now: datetime) -> dict[str, int]:
    transcripts = _transcripts(p, now)
    return {
        "accounts": _count(db, User, _inactive_accounts(p, now)),
        "audit_deleted": _count(db, AuditEvent, _audit(p, now)),
        "audit_network_stripped": _count(db, AuditEvent, _audit_network(p, now)),
        "totp_cleared": _count(db, User, _totp_setups(now)),
        "media": _count(db, Job, _media(p, now)),
        "transcripts": _count(db, Job, transcripts),
        "transcript_bytes": _transcript_bytes(db, transcripts),
        "job_records": _count(db, Job, _job_records(p, now)),
        "failed_job_records": _count(db, Job, _failed_job_records(p, now)),
    }


def preview(candidate: policy.RetentionPolicy, *, now: datetime | None = None) -> dict[str, int]:
    """What a run would do now under ``candidate`` if its mode were "on" (database
    counts only; objects without a job are not listed here, the last run's
    ``orphan_*`` counts tell). Also counts the steps that run in every mode."""
    with SyncSessionLocal() as db:
        now = now or db.execute(select(func.now())).scalar_one()
        counts = {
            "stale_jobs": _count(db, Job, _stale_jobs(now)),
            "erasures_pending": _count(db, User, _pending_erasures()),
        }
        counts.update(_time_based_counts(db, candidate, now))
    return counts


@dataclass(frozen=True)
class InactiveAccount:
    id: uuid.UUID
    email: str
    last_activity_at: datetime


@dataclass(frozen=True)
class PreviewReport:
    now: datetime
    counts: dict[str, int]
    # The accounts the inactivity period selects, longest inactive first (capped).
    accounts: list[InactiveAccount]

    @property
    def deletions(self) -> int:
        """Rows the time-based steps would delete or change."""
        return sum(self.counts.get(k, 0) for k in PREVIEW_DELETION_KEYS)


def preview_report(candidate: policy.RetentionPolicy, *, account_limit: int = 50) -> PreviewReport:
    """``preview`` plus the accounts it would erase for inactivity, for the admin
    UI. The e-mail addresses go to the admin's screen only: never into a log, the
    run log or the audit log."""
    with SyncSessionLocal() as db:
        now = db.execute(select(func.now())).scalar_one()
        accounts: list[InactiveAccount] = []
        criteria = _inactive_accounts(candidate, now)
        if criteria and account_limit > 0:
            rows = db.execute(
                select(User.id, User.email, User.last_activity_at)
                .where(*criteria)
                .order_by(User.last_activity_at, User.id)
                .limit(account_limit)
            ).all()
            accounts = [InactiveAccount(r.id, r.email, r.last_activity_at) for r in rows]
    return PreviewReport(now=now, counts=preview(candidate, now=now), accounts=accounts)


# ---- Run log -----------------------------------------------------------------------
_TIME_BASED = (
    "accounts",
    "audit_deleted",
    "audit_network_stripped",
    "totp_cleared",
    "media",
    "transcripts",
    "transcript_bytes",
    "job_records",
    "failed_job_records",
)
_ALWAYS = (
    "stale_jobs",
    "erasures_finished",
    "erasures_pending",
    "orphan_uploads",
    "orphan_transcripts",
)
# Counts that say something was (or would be) deleted or changed.
_CHANGES = tuple(
    k for k in (*_ALWAYS, *_TIME_BASED) if k not in ("erasures_pending", "transcript_bytes")
)
# The time-based counts that are deletions or changes (a preview's total).
PREVIEW_DELETION_KEYS = tuple(k for k in _TIME_BASED if k != "transcript_bytes")


@dataclass
class RunResult:
    run_id: uuid.UUID
    trigger: Trigger
    # The mode recorded for the run: the effective mode, "dry_run" for a forced dry run.
    mode: policy.RetentionMode
    counts: dict[str, Any]
    errors: int
    error_summary: str | None
    # Stopped early (time budget or shutdown); the next run continues.
    incomplete: bool


class _Stop(Exception):
    """The run's time is up or the process is shutting down."""


@dataclass
class _Run:
    eff: policy.EffectiveRetention
    trigger: Trigger
    # Force counting for every step (CLI --dry-run): nothing is changed at all.
    dry_run: bool
    now: datetime
    batch_size: int
    deadline: float
    should_stop: Callable[[], bool]
    # Delete objects without a job even when there are suspiciously many (CLI).
    force_orphans: bool = False
    counts: dict[str, Any] = field(default_factory=dict)
    # Steps that only counted ("would delete").
    preview: list[str] = field(default_factory=list)
    problems: Counter[str] = field(default_factory=Counter)
    incomplete: bool = False

    # ---- helpers -------------------------------------------------------------------
    @property
    def mode(self) -> policy.RetentionMode:
        return "dry_run" if self.dry_run else self.eff.mode

    def time_based_counts_only(self) -> bool:
        return self.dry_run or self.eff.counts_only

    def check_time(self) -> None:
        if time.monotonic() >= self.deadline or self.should_stop():
            self.incomplete = True
            raise _Stop

    def problem(self, message: str) -> None:
        """A failed item or step, as a fixed English string (never keys or addresses)."""
        self.problems[message] += 1

    def add(self, key: str, n: int = 1) -> None:
        self.counts[key] = self.counts.get(key, 0) + n

    def count_only(self, key: str, entity: Any, criteria: list[ColumnElement[bool]]) -> None:
        with SyncSessionLocal() as db:
            self.counts[key] = _count(db, entity, criteria)
        self.preview.append(key)

    def batches(self, build: Callable[[], Select], id_col: Any) -> Iterator[list[Any]]:
        """Rows of ``build()`` in batches, in ``id_col`` order (keyset): a row
        handled in this run (done, failed or skipped) is not selected again, so a
        row that keeps failing waits for the next run."""
        last: Any = None
        while True:
            self.check_time()
            stmt = build().order_by(id_col).limit(self.batch_size)
            if last is not None:
                stmt = stmt.where(id_col > last)
            with SyncSessionLocal() as db:
                rows = db.execute(stmt).all()
            if not rows:
                return
            last = rows[-1][0]
            yield rows

    # ---- steps that run in every mode ------------------------------------------------
    def stale_jobs(self) -> None:
        criteria = _stale_jobs(self.now)
        if self.dry_run:
            self.count_only("stale_jobs", Job, criteria)
            return
        self.counts["stale_jobs"] = 0
        for rows in self.batches(lambda: select(Job.id).where(*criteria), Job.id):
            with SyncSessionLocal() as db:
                ids = (
                    db.execute(
                        select(Job.id)
                        .where(Job.id.in_([r.id for r in rows]), *criteria)
                        .with_for_update(skip_locked=True)
                    )
                    .scalars()
                    .all()
                )
                if ids:
                    db.execute(
                        update(Job)
                        .where(Job.id.in_(ids))
                        .values(
                            status=JobStatus.failed,
                            stage="failed",
                            error=STALE_JOB_ERROR,
                            finished_at=self.now,
                        )
                    )
                db.commit()
            self.add("stale_jobs", len(ids))
            if ids:
                log.info("stale_jobs_failed", count=len(ids))

    def erasures(self) -> None:
        with SyncSessionLocal() as db:
            ids = list(
                db.execute(
                    select(User.id)
                    .where(*_pending_erasures())
                    .order_by(User.deletion_requested_at)
                    .limit(_MAX_ERASURES_PER_RUN)
                ).scalars()
            )
        self.counts["erasures_finished"] = 0
        self.counts["erasures_pending"] = len(ids)
        if self.dry_run:
            return
        for user_id in ids:
            self.check_time()
            if self._finish_erasure(user_id):
                self.counts["erasures_pending"] -= 1

    def _finish_erasure(self, user_id: uuid.UUID) -> bool:
        try:
            result = erasure.finish_user_erasure(user_id)
        except Exception as exc:  # noqa: BLE001 — one account must not stop the others
            log.error("retention_erasure_failed", error=type(exc).__name__)
            self.problem("erasures: an account could not be erased")
            return False
        if result.done:
            self.add("erasures_finished")
        elif result.reason == "storage":
            self.problem("erasures: object storage or Redis unavailable")
        # active_jobs, last_admin, busy: not an error; a later run finishes it.
        return result.done

    def orphans(self) -> None:
        """Objects no account or job refers to. "No job refers to it" is only as
        true as the database: after pgdata was lost or re-initialised (an empty
        schema, at most the bootstrap admin), or restored from an older dump,
        every recording and transcript, or those of every newer job, would look
        orphaned, and MinIO is not in the backup. So a bucket's objects are
        listed in full first and held back (counted under ``<key>_held``, a run
        problem, nothing deleted) while the database has no account or no job,
        or when more than ``ORPHAN_HOLD_SHARE`` of the listed objects (and at
        least ``ORPHAN_HOLD_MIN``) have none. ``force_orphans`` (CLI) deletes
        them anyway."""
        self.counts["orphan_uploads"] = 0
        self.counts["orphan_transcripts"] = 0
        if self.dry_run:
            self.preview += ["orphan_uploads", "orphan_transcripts"]
        with SyncSessionLocal() as db:
            empty = any(
                db.execute(select(col).limit(1)).first() is None for col in (User.id, Job.id)
            )
        older_than = self.now - ORPHAN_GRACE
        for key, bucket, prefix, find in (
            ("orphan_uploads", settings.minio_bucket_uploads, "uploads/", _unreferenced_uploads),
            (
                "orphan_transcripts",
                settings.minio_bucket_transcripts,
                "transcripts/",
                _unreferenced_transcripts,
            ),
        ):
            listed = 0
            found: list[str] = []
            batch: list[str] = []
            try:
                for obj in minio_client.iter_objects(bucket, prefix, older_than=older_than):
                    listed += 1
                    batch.append(obj.key)
                    if len(batch) >= self.batch_size:
                        # Listing a large bucket takes time.
                        self.check_time()
                        found += find(batch)
                        batch = []
                if batch:
                    found += find(batch)
            except minio_client.StorageError:
                self.problem(f"{key}: object storage error while listing")
                continue
            if not found:
                continue
            too_many = len(found) >= ORPHAN_HOLD_MIN and len(found) > ORPHAN_HOLD_SHARE * listed
            if (empty or too_many) and not self.force_orphans:
                self.counts[f"{key}_held"] = len(found)
                why = "the database has no account or no job" if empty else "too many"
                self.problem(f"{key}: held back, {why}; nothing deleted (see --force-orphans)")
                log.warning("orphans_held", step=key, unreferenced=len(found), listed=listed)
                continue
            self._remove_orphans(key, bucket, found)

    def _remove_orphans(self, key: str, bucket: str, keys: list[str]) -> None:
        for object_key in keys:
            self.check_time()
            if self.dry_run:
                self.add(key)
                continue
            try:
                minio_client.remove_object(bucket, object_key)
            except minio_client.StorageError:
                self.problem(f"{key}: object storage error")
                continue
            self.add(key)

    def lifecycle(self) -> None:
        status, failed = apply_lifecycle(self.eff, check_only=self.dry_run)
        for _ in range(failed):
            self.problem("lifecycle: object storage error")
        self.counts["lifecycle"] = status

    # ---- time-based steps ----------------------------------------------------------
    def accounts(self) -> None:
        p = self.eff.policy
        criteria = _inactive_accounts(p, self.now)
        if not criteria:
            self.counts["accounts"] = 0
            return
        if self.time_based_counts_only():
            self.count_only("accounts", User, criteria)
            return
        self.counts["accounts"] = 0
        cutoff = self.now - _days(p.inactive_account_days)
        for rows in self.batches(lambda: select(User.id).where(*criteria), User.id):
            for row in rows:
                self.check_time()
                try:
                    # Checked again under the row lock: a sign-in since the
                    # selection, a disabled account or a new admin is spared.
                    erasure.request_user_erasure(row.id, by="retention", inactive_before=cutoff)
                except (erasure.NoLongerInactive, erasure.UserNotFound):
                    continue
                except Exception as exc:  # noqa: BLE001
                    log.error("retention_account_erasure_failed", error=type(exc).__name__)
                    self.problem("accounts: erasure could not be requested")
                    continue
                self.add("accounts")
                # Phase 2 at once when nothing runs; otherwise a later run finishes it.
                self._finish_erasure(row.id)

    def _db_batches(
        self,
        key: str,
        entity: Any,
        criteria: list[ColumnElement[bool]],
        apply: Callable[[Session, Select], int],
    ) -> None:
        """A time-based step that only changes the database, batch by batch."""
        if not criteria:
            self.counts[key] = 0
            return
        if self.time_based_counts_only():
            self.count_only(key, entity, criteria)
            return
        self.counts[key] = 0
        while True:
            self.check_time()
            ids = (
                select(entity.id)
                .where(*criteria)
                .limit(self.batch_size)
                .with_for_update(skip_locked=True)
                .scalar_subquery()
            )
            with SyncSessionLocal() as db:
                n = apply(db, ids)
                db.commit()
            self.add(key, n)
            if n < self.batch_size:
                return

    def audit(self) -> None:
        def remove(db: Session, ids: Select) -> int:
            return db.execute(delete(AuditEvent).where(AuditEvent.id.in_(ids))).rowcount

        self._db_batches("audit_deleted", AuditEvent, _audit(self.eff.policy, self.now), remove)

    def audit_network(self) -> None:
        def strip(db: Session, ids: Select) -> int:
            return db.execute(
                update(AuditEvent)
                .where(AuditEvent.id.in_(ids))
                .values(source_ip=None, user_agent=None, correlation_id=None)
            ).rowcount

        criteria = _audit_network(self.eff.policy, self.now)
        self._db_batches("audit_network_stripped", AuditEvent, criteria, strip)

    def totp_setups(self) -> None:
        def clear(db: Session, ids: Select) -> int:
            return db.execute(
                update(User)
                .where(User.id.in_(ids))
                # Keep updated_at: clearing an abandoned setup is not an account change.
                .values(totp_secret_enc=None, totp_setup_at=None, updated_at=User.updated_at)
            ).rowcount

        self._db_batches("totp_cleared", User, _totp_setups(self.now), clear)

    def _job_step(
        self,
        key: str,
        criteria: list[ColumnElement[bool]],
        handle: Callable[[Any], bool],
    ) -> None:
        """A time-based step over jobs: objects first (``handle``), per job."""
        if not criteria:
            self.counts[key] = 0
            return
        if self.time_based_counts_only():
            self.count_only(key, Job, criteria)
            if key == "transcripts":
                with SyncSessionLocal() as db:
                    self.counts["transcript_bytes"] = _transcript_bytes(db, criteria)
                self.preview.append("transcript_bytes")
            return
        self.counts[key] = 0

        def build() -> Select:
            return select(Job.id, Job.user_id, Job.input_key).where(*criteria)

        for rows in self.batches(build, Job.id):
            for row in rows:
                self.check_time()
                if handle(row):
                    self.add(key)

    @staticmethod
    def _locked_job(db: Session, job_id: uuid.UUID, criteria: list) -> Job | None:
        """The job, locked, if it still matches; None if gone, changed or held."""
        return db.execute(
            select(Job).where(Job.id == job_id, *criteria).with_for_update(skip_locked=True)
        ).scalar_one_or_none()

    def media(self) -> None:
        criteria = _media(self.eff.policy, self.now)

        def handle(row: Any) -> bool:
            with SyncSessionLocal() as db:
                # A new job may have taken the upload since the selection.
                if db.execute(select(_unfinished_user_of(row.input_key))).scalar_one():
                    return False
            try:
                _remove_media(row.user_id, row.input_key)
            except minio_client.StorageError:
                self.problem("media: object storage error")
                return False
            with SyncSessionLocal() as db:
                if self._locked_job(db, row.id, criteria) is None:
                    return False
                # Every finished job of this upload: its media is gone for all of them.
                db.execute(
                    update(Job)
                    .where(
                        Job.input_key == row.input_key,
                        Job.status.in_(TERMINAL),
                        Job.media_purged_at.is_(None),
                    )
                    .values(media_purged_at=self.now, updated_at=Job.updated_at)
                )
                db.commit()
            return True

        self._job_step("media", criteria, handle)

    def transcripts(self) -> None:
        criteria = _transcripts(self.eff.policy, self.now)
        transcripts_bucket = settings.minio_bucket_transcripts

        def handle(row: Any) -> bool:
            try:
                minio_client.remove_prefix_strict(
                    transcripts_bucket, f"transcripts/{row.user_id}/{row.id}/"
                )
            except minio_client.StorageError:
                self.problem("transcripts: object storage error")
                return False
            with SyncSessionLocal() as db:
                if self._locked_job(db, row.id, criteria) is None:
                    return False
                size = _bytes_of(db, [row.id])
                db.execute(delete(TranscriptArtifact).where(TranscriptArtifact.job_id == row.id))
                # Decision D6: the filename goes with the transcripts.
                db.execute(
                    update(Job)
                    .where(Job.id == row.id)
                    .values(
                        output_keys=None,
                        original_filename=None,
                        artifacts_purged_at=self.now,
                        updated_at=Job.updated_at,
                    )
                )
                db.commit()
            self.add("transcript_bytes", size)
            return True

        self.counts["transcript_bytes"] = 0
        self._job_step("transcripts", criteria, handle)

    def _delete_jobs(self, key: str, criteria: list[ColumnElement[bool]]) -> None:
        def handle(row: Any) -> bool:
            with SyncSessionLocal() as db:
                other = aliased(Job)
                # The upload stays while another job uses it; it goes with that job.
                shared = db.execute(
                    select(
                        exists().where(
                            other.input_key == row.input_key,
                            other.user_id == row.user_id,
                            other.id != row.id,
                        )
                    )
                ).scalar_one()
            try:
                erasure.remove_job_objects(row.user_id, row.id, row.input_key, keep_media=shared)
            except minio_client.StorageError:
                self.problem(f"{key}: object storage error")
                return False
            with SyncSessionLocal() as db:
                if self._locked_job(db, row.id, criteria) is None:
                    return False
                db.execute(delete(Job).where(Job.id == row.id))  # artifacts cascade
                # Same transaction: deleted again if a restored backup brings it back.
                db.execute(journal.entry_statement("job", row.id))
                db.commit()
            return True

        self._job_step(key, criteria, handle)

    def job_records(self) -> None:
        self._delete_jobs("job_records", _job_records(self.eff.policy, self.now))

    def failed_job_records(self) -> None:
        self._delete_jobs("failed_job_records", _failed_job_records(self.eff.policy, self.now))

    # ---- the run ------------------------------------------------------------------
    def execute(self) -> None:
        steps: list[tuple[str, Callable[[], None]]] = [
            ("stale_jobs", self.stale_jobs),
            ("erasures", self.erasures),
        ]
        if self.eff.mode != "off" or self.dry_run:
            steps += [
                ("accounts", self.accounts),
                ("audit", self.audit),
                ("audit_network", self.audit_network),
                ("totp_setups", self.totp_setups),
                ("media", self.media),
                ("transcripts", self.transcripts),
                ("job_records", self.job_records),
                ("failed_job_records", self.failed_job_records),
            ]
        steps.append(("orphans", self.orphans))
        for name, step in steps:
            try:
                step()
            except _Stop:
                break
            except Exception as exc:  # noqa: BLE001 — the other steps still run
                # The exception text may hold SQL parameters: type only.
                log.error("retention_step_failed", step=name, error=type(exc).__name__)
                self.problem(f"{name}: step failed")
        # Always, also after the budget ran out: cheap, and it must follow the mode.
        try:
            self.lifecycle()
        except Exception as exc:  # noqa: BLE001
            log.error("retention_step_failed", step="lifecycle", error=type(exc).__name__)
            self.problem("lifecycle: step failed")


# ---- Bucket lifecycle (decision D11) ------------------------------------------------
def _areas() -> list[tuple[str, str]]:
    return [
        ("uploads", settings.minio_bucket_uploads),
        ("transcripts", settings.minio_bucket_transcripts),
    ]


def wanted_lifecycle(eff: policy.EffectiveRetention) -> dict[str, dict[str, int]]:
    """{bucket: {prefix: days}} as the app wants it now. Outside mode "on" no rule
    at all: the lifecycle would delete regardless of a preview or of "off"."""
    wanted: dict[str, dict[str, int]] = {bucket: {} for _, bucket in _areas()}
    if eff.mode != "on":
        return wanted
    days = policy.lifecycle_days(eff.policy, upload_min_days=upload_lifecycle_min_days())
    for area, bucket in _areas():
        if days[area]:
            wanted[bucket][f"{area}/"] = days[area]
    return wanted


def apply_lifecycle(
    eff: policy.EffectiveRetention, *, check_only: bool = False
) -> tuple[dict[str, str], int]:
    """Make the buckets' lifecycle rules what ``wanted_lifecycle`` says (or only
    check them). Returns ({area: ok|missing|drift|error}, buckets that failed)."""
    status: dict[str, str] = {}
    failed = 0
    for bucket, rules in wanted_lifecycle(eff).items():
        if check_only:
            state = minio_client.get_lifecycle_status(bucket, rules)
        else:
            try:
                state = minio_client.reconcile_lifecycle(bucket, rules)
            except minio_client.StorageError:
                state = "error"
        if state == "error":
            failed += 1
        for area, area_bucket in _areas():
            if area_bucket == bucket:
                status[area] = state
    return status, failed


@dataclass(frozen=True)
class LifecycleArea:
    area: str
    bucket: str
    # Expiry the app wants for the area; None = no rule (mode not "on", or period 0).
    days: int | None
    # ok | missing | drift | error, as get_lifecycle_status reports it.
    state: str


def lifecycle_overview(eff: policy.EffectiveRetention) -> list[LifecycleArea]:
    """The wanted lifecycle rule of each area and whether the bucket has it now
    (reads the buckets, changes nothing)."""
    wanted = wanted_lifecycle(eff)
    status, _ = apply_lifecycle(eff, check_only=True)
    return [
        LifecycleArea(area, bucket, wanted[bucket].get(f"{area}/"), status[area])
        for area, bucket in _areas()
    ]


def purge_media_on_completion(job_id: uuid.UUID) -> bool:
    """Delete a finished job's source media right away (decision D7): the
    worker's hook at every end of a job. Only while retention deletes (mode
    "on") and the policy says so; never while another unfinished job uses the
    same upload. Every finished job of that upload gets ``media_purged_at``.

    Returns True when the media was deleted now. Raises
    ``minio_client.StorageError``: the ``media`` step of the next run retries
    (``MEDIA_COMPLETION_GRACE`` after the job's end)."""
    with SyncSessionLocal() as db:
        eff = effective_retention(get_row_sync(db))
        if not (eff.deletes and eff.policy.media_delete_on_completion):
            return False
        job = db.get(Job, job_id)
        if job is None or job.status not in TERMINAL or job.media_purged_at is not None:
            return False
        if db.execute(select(_unfinished_user_of(job.input_key))).scalar_one():
            return False
        user_id, input_key = job.user_id, job.input_key
    _remove_media(user_id, input_key)
    with SyncSessionLocal() as db:
        db.execute(
            update(Job)
            .where(
                Job.input_key == input_key,
                Job.status.in_(TERMINAL),
                Job.media_purged_at.is_(None),
            )
            .values(media_purged_at=func.now(), updated_at=Job.updated_at)
        )
        db.commit()
    return True


def _remove_media(user_id: uuid.UUID, input_key: str) -> None:
    """Delete a job's source media: its upload folder, or the single object when
    the key has an unexpected shape."""
    bucket = settings.minio_bucket_uploads
    folder = input_key.rsplit("/", 1)[0] + "/"
    if folder.startswith(f"uploads/{user_id}/") and folder.count("/") == 3:
        minio_client.remove_prefix_strict(bucket, folder)
    else:
        minio_client.remove_object(bucket, input_key)


# ---- Objects no account or job refers to (T43) ---------------------------------------
_UNREFERENCED_UPLOADS = text(
    """
    SELECT k.key FROM unnest(CAST(:keys AS text[])) AS k(key)
    WHERE NOT EXISTS (
        SELECT 1 FROM jobs j WHERE j.input_key = k.key AND j.media_purged_at IS NULL
    )
    """
).bindparams(bindparam("keys", type_=ARRAY(String)))

_UNREFERENCED_TRANSCRIPTS = text(
    """
    SELECT t.key
    FROM unnest(CAST(:keys AS text[]), CAST(:jobs AS uuid[]), CAST(:users AS uuid[]))
        AS t(key, job_id, user_id)
    WHERE NOT EXISTS (
        SELECT 1 FROM jobs j
        WHERE j.id = t.job_id AND j.user_id = t.user_id AND j.artifacts_purged_at IS NULL
    )
    """
).bindparams(
    bindparam("keys", type_=ARRAY(String)),
    bindparam("jobs", type_=ARRAY(String)),
    bindparam("users", type_=ARRAY(String)),
)


def _unreferenced_uploads(keys: list[str]) -> list[str]:
    """Upload objects no job needs: no job references the key (its account or job
    is gone, or it was never used for a job), or only jobs whose source media
    retention already deleted (an upload URL reused after that)."""
    ours = [k for k in keys if _UPLOAD_KEY.fullmatch(k)]
    if not ours:
        return []
    with SyncSessionLocal() as db:
        return list(db.execute(_UNREFERENCED_UPLOADS, {"keys": ours}).scalars())


def _unreferenced_transcripts(keys: list[str]) -> list[str]:
    """Transcript objects without their job (job or account deleted), or of a job
    whose transcripts retention already deleted."""
    parsed = [(k, m) for k in keys if (m := _TRANSCRIPT_KEY.fullmatch(k))]
    if not parsed:
        return []
    params = {
        "keys": [k for k, _ in parsed],
        "jobs": [m["job"] for _, m in parsed],
        "users": [m["user"] for _, m in parsed],
    }
    with SyncSessionLocal() as db:
        return list(db.execute(_UNREFERENCED_TRANSCRIPTS, params).scalars())


# ---- Locking and the run -----------------------------------------------------------
@contextmanager
def run_lock() -> Iterator[bool]:
    """The advisory lock that keeps retention runs apart (maintenance service, CLI).
    Yields False when another process holds it. Held on a connection of its own;
    the lock goes with that connection if the process dies."""
    conn = sync_engine.connect()
    acquired = False
    try:
        acquired = bool(
            conn.execute(
                text("SELECT pg_try_advisory_lock(hashtext(:name))"), {"name": _LOCK_NAME}
            ).scalar_one()
        )
        conn.commit()
        yield acquired
    finally:
        try:
            if acquired:
                conn.execute(
                    text("SELECT pg_advisory_unlock(hashtext(:name))"), {"name": _LOCK_NAME}
                )
                conn.commit()
        except Exception:  # noqa: BLE001 — never return a connection that may hold it
            conn.invalidate()
        conn.close()


def run_retention(
    *,
    trigger: Trigger = "schedule",
    dry_run: bool = False,
    should_stop: Callable[[], bool] | None = None,
    budget: timedelta = RUN_BUDGET,
    batch_size: int | None = None,
    force_orphans: bool = False,
) -> RunResult | None:
    """One retention run under the advisory lock; None when another run holds it.

    ``dry_run`` counts every step, the explicit ones included, and changes
    nothing (not even the lifecycle rules). ``force_orphans`` deletes objects
    without a job that the run would otherwise hold back (``_Run.orphans``)."""
    with run_lock() as acquired:
        if not acquired:
            log.info("retention_run_skipped", reason="another run holds the lock")
            return None
        with SyncSessionLocal() as db:
            now = db.execute(select(func.now())).scalar_one()
            eff = effective_retention(get_row_sync(db))
        run = _Run(
            eff=eff,
            trigger=trigger,
            dry_run=dry_run,
            now=now,
            batch_size=batch_size or settings.retention_batch_size,
            deadline=time.monotonic() + budget.total_seconds(),
            should_stop=should_stop or (lambda: False),
            force_orphans=force_orphans,
        )
        log.info("retention_run_started", trigger=trigger, mode=run.mode)
        run.execute()
        return _record(run)


def sync_lifecycle() -> dict[str, str] | None:
    """Reconcile only the bucket lifecycle rules with the current settings (the
    maintenance service calls it as soon as the settings change, so a longer
    period or a switch to preview/off reaches the buckets within a poll, not an
    interval). None when a run holds the lock; that run reconciles them."""
    with run_lock() as acquired:
        if not acquired:
            return None
        with SyncSessionLocal() as db:
            eff = effective_retention(get_row_sync(db))
        status, failed = apply_lifecycle(eff)
    log.info("retention_lifecycle_synced", mode=eff.mode, failed=failed, **status)
    return status


def _summary(problems: Counter[str]) -> str | None:
    if not problems:
        return None
    return "; ".join(f"{msg} ({n})" for msg, n in sorted(problems.items()))[:2000]


def _record(run: _Run) -> RunResult:
    """Write the run log row, the audit event and prune the log, in one transaction."""
    counts: dict[str, Any] = dict(run.counts)
    numbers = {k: v for k, v in counts.items() if isinstance(v, int) and not isinstance(v, bool)}
    applied = {k: v for k, v in numbers.items() if k in _CHANGES and k not in run.preview and v > 0}
    errors = sum(run.problems.values())
    counts["preview"] = sorted(set(run.preview))
    # What the run actually changed or deleted (previews excluded).
    counts["changed"] = sum(applied.values())
    if run.incomplete:
        counts["incomplete"] = True
    summary = _summary(run.problems)
    detail = {"mode": run.mode, "trigger": run.trigger, "errors": errors, **applied}
    with SyncSessionLocal() as db:
        finished = db.execute(select(func.now())).scalar_one()
        row = RetentionRun(
            started_at=run.now,
            finished_at=finished,
            trigger=run.trigger,
            mode=run.mode,
            counts=counts,
            errors=errors,
            error_summary=summary,
        )
        db.add(row)
        # The audit log records what a run changed (and failures), not every
        # preview: counts only, no actor, no request data.
        if applied or errors:
            db.add(audit_row(event_type=RETENTION_RUN, detail=detail))
        _prune_runs(db, run, finished)
        db.commit()
        run_id = row.id
    if applied or errors:
        log_audit(RETENTION_RUN, detail=detail)
    log.info(
        "retention_run_finished",
        trigger=run.trigger,
        mode=run.mode,
        errors=errors,
        incomplete=run.incomplete,
        **numbers,
    )
    return RunResult(
        run_id=run_id,
        trigger=run.trigger,
        mode=run.mode,
        counts=counts,
        errors=errors,
        error_summary=summary,
        incomplete=run.incomplete,
    )


def _prune_runs(db: Session, run: _Run, now: datetime) -> None:
    quiet = (
        (RetentionRun.errors == 0)
        & (func.coalesce(RetentionRun.counts["changed"].as_integer(), 0) == 0)
        & (RetentionRun.started_at < now - QUIET_RUN_KEEP)
    )
    db.execute(delete(RetentionRun).where(quiet))
    audit_days = run.eff.policy.audit_days
    if audit_days:
        keep = timedelta(days=max(audit_days, MIN_RUN_HISTORY_DAYS))
        db.execute(delete(RetentionRun).where(RetentionRun.started_at < now - keep))


# ---- Run requests ("Jetzt ausführen") and settings changes ---------------------------
def settings_state() -> tuple[datetime | None, datetime | None]:
    """(run requested at, settings last changed at) of the runtime settings row:
    an admin's pending run request, and a version to notice settings changes."""
    with SyncSessionLocal() as db:
        row = db.execute(
            select(RuntimeSettings.retention_run_requested_at, RuntimeSettings.updated_at).where(
                RuntimeSettings.id == ROW_ID
            )
        ).first()
    return (row[0], row[1]) if row is not None else (None, None)


def requested_run() -> datetime | None:
    """When an admin asked for a run that has not happened yet."""
    return settings_state()[0]


def clear_run_request(seen: datetime) -> None:
    """Clear the request a run has served; a newer one stays for the next run."""
    with SyncSessionLocal() as db:
        db.execute(
            update(RuntimeSettings)
            .where(
                RuntimeSettings.id == ROW_ID,
                RuntimeSettings.retention_run_requested_at <= seen,
            )
            # Not a settings change: keep updated_at (shown as "last changed").
            .values(retention_run_requested_at=None, updated_at=RuntimeSettings.updated_at)
        )
        db.commit()
