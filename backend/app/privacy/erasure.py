"""Account erasure, and the storage behind a job.

Shared by the admin API, the worker, the maintenance service and the CLI. The
code is synchronous (``SyncSessionLocal``, sync MinIO and Redis clients); the API
calls it through the threadpool.

Erasing an account takes two phases, so a job that a worker still holds is
never deleted under it:

1. ``request_user_erasure`` marks the account (``disabled``,
   ``deletion_requested_at``/``_by``) and writes the audit event
   ``user_deletion_requested`` in the same transaction. Jobs that have not
   started are canceled at once; running ones get the cancel flag, which the
   worker checks between its stages. Then every session of the account ends.
   From here on the account can neither sign in (password or SSO) nor be
   enabled, changed or promoted again.
2. ``finish_user_erasure`` waits while a job of the account is running. A job
   that is still "running" after the worker's hard time limit plus a margin has
   no worker any more (Celery kills a task at that limit) and does not hold the
   erasure up. Then, under a lock on the account row: end the sessions again,
   delete both storage prefixes (``uploads/<id>/``, ``transcripts/<id>/``), and
   only after that pseudonymise the account's audit rows (decision D5), delete
   the row (its jobs and transcript rows cascade), write ``user_deleted`` and
   the erasure journal entry (app/privacy/journal.py), all in one transaction.
   Last, the account's rate-limit counters go. A storage or Redis error rolls
   the transaction back; the erasure stays pending and is tried again.

Neither phase depends on the retention mode: an erasure is explicit, not
time-based. Phase 2 runs at once when nothing is running (``DELETE
/api/admin/users/…`` answers 204), otherwise when the worker ends the account's
last job, and from ``finish_pending_erasures`` (the maintenance service, and
``python -m app.manage finish-erasures``).

Outside this module's reach, by design: the account at the identity provider
stays (the next SSO login creates a new, empty account; decision D10). A
presigned upload URL issued before phase 1 stays valid until it expires
(``UPLOAD_URL_TTL``), so a browser still uploading can write one object under
``uploads/<id>/`` afterwards; it is left to the cleanup of objects without an
account and to the bucket lifecycle rule. Backups keep their copies until they
rotate; the erasure journal lets an operator delete the account again after
restoring one (app/privacy/journal.py).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from redis.exceptions import RedisError
from sqlalchemy import String, bindparam, delete, func, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.audit import (
    LOGIN_FAILURE,
    LOGIN_LOCKED,
    OIDC_PROVISIONED,
    REAUTH_FAILURE,
    USER_DELETED,
    USER_DELETION_REQUESTED,
    AuditMeta,
    audit_row,
    log_audit,
)
from app.config import settings
from app.db import SyncSessionLocal
from app.logging_config import get_logger
from app.models import AppRole, AuditEvent, Job, JobStatus, User
from app.privacy.journal import entry_statement
from app.redis_client import request_cancel_sync, sync_ratelimit_redis
from app.security.pseudonym import email_ref
from app.security.ratelimit import forget_user_counters
from app.security.sessions import destroy_all_user_sessions_sync
from app.storage import minio_client
from app.transcription.celery_app import celery_app

log = get_logger("privacy.erasure")

# "restore": the erasure journal was replayed after a database restore.
ErasureBy = Literal["admin", "self", "retention", "restore"]
# Why an erasure is still pending:
#   active_jobs  a worker still holds a job of the account
#   storage      object storage or Redis failed (nothing was deleted)
#   last_admin   no other enabled admin would be left
#   busy         another process is finishing the same erasure right now
PendingReason = Literal["active_jobs", "storage", "last_admin", "busy"]

_NOT_STARTED = (JobStatus.pending, JobStatus.queued)
_ACTIVE = (JobStatus.pending, JobStatus.queued, JobStatus.running)
# Beyond the worker's hard time limit: room for a task redelivered after a
# worker crash to reach its cancel check.
_ABANDONED_MARGIN = timedelta(hours=1)
# How long phase 2 waits for the account row another finisher has locked.
_LOCK_TIMEOUT = "30s"
# Audit events whose detail names the actor's own address at that time (also an
# earlier one: SSO sign-ins overwrite users.email).
_OWN_ADDRESS_EVENTS = (LOGIN_FAILURE, LOGIN_LOCKED, REAUTH_FAILURE, OIDC_PROVISIONED)
# Decision D5: keep event type, time and the (then dangling) account UUID; drop
# the network data and every e-mail address or e-mail reference.
_PSEUDONYMISE_AUDIT = text(
    """
    UPDATE audit_events
    SET source_ip = NULL,
        user_agent = NULL,
        correlation_id = NULL,
        detail = CASE WHEN jsonb_typeof(detail) = 'object'
                      THEN detail - 'email' - 'email_ref'
                      ELSE detail END
    WHERE actor_user_id = :uid
       OR lower(detail ->> 'email') = ANY(:emails)
       OR detail ->> 'email_ref' = ANY(:refs)
    """
).bindparams(
    bindparam("emails", type_=ARRAY(String)),
    bindparam("refs", type_=ARRAY(String)),
)


@dataclass(frozen=True)
class ErasureResult:
    done: bool
    reason: PendingReason | None = None
    # done: jobs deleted with the account; pending (active_jobs): jobs still running.
    jobs: int = 0


class UserNotFound(LookupError):
    pass


class LastActiveAdmin(Exception):
    """Erasing this account would leave no enabled admin."""


class NoLongerInactive(Exception):
    """Retention selected the account as inactive, but it is not (any more): it
    signed in meanwhile, was disabled, became an admin or is already being erased."""


def abandoned_after() -> timedelta:
    """How long a job may stay running before an erasure stops waiting for it."""
    return timedelta(seconds=settings.task_time_limit_seconds) + _ABANDONED_MARGIN


# ---- Storage --------------------------------------------------------------------
def user_prefixes(user_id: uuid.UUID | str) -> list[tuple[str, str]]:
    """(bucket, prefix) of everything an account stored."""
    return [
        (settings.minio_bucket_uploads, f"uploads/{user_id}/"),
        (settings.minio_bucket_transcripts, f"transcripts/{user_id}/"),
    ]


def job_prefixes(
    user_id: uuid.UUID | str,
    job_id: uuid.UUID | str,
    input_key: str,
    *,
    keep_media: bool = False,
) -> list[tuple[str, str]]:
    """(bucket, prefix) of one job: its upload folder ``uploads/<user>/<upload>/``
    and its transcripts ``transcripts/<user>/<job>/``. The upload folder is left
    out with ``keep_media`` (another job uses the same upload; it goes with that
    job) and when the key does not have the shape ``POST /uploads`` issues."""
    prefixes: list[tuple[str, str]] = []
    if not keep_media:
        upload_dir = input_key.rsplit("/", 1)[0] + "/"
        if upload_dir.startswith(f"uploads/{user_id}/") and upload_dir.count("/") == 3:
            prefixes.append((settings.minio_bucket_uploads, upload_dir))
        else:
            log.warning("job_media_key_unexpected", job_id=str(job_id))
    prefixes.append((settings.minio_bucket_transcripts, f"transcripts/{user_id}/{job_id}/"))
    return prefixes


def remove_job_objects(
    user_id: uuid.UUID | str,
    job_id: uuid.UUID | str,
    input_key: str,
    *,
    keep_media: bool = False,
) -> int:
    """Delete a job's objects before its row goes. Returns the number deleted;
    raises ``minio_client.StorageError`` (the caller keeps the row then)."""
    return sum(
        minio_client.remove_prefix_strict(bucket, prefix)
        for bucket, prefix in job_prefixes(user_id, job_id, input_key, keep_media=keep_media)
    )


# ---- Helpers --------------------------------------------------------------------
def _lock_admin_accounts(db: Session) -> None:
    # Serialises erasures of admins, so two admins erasing each other at the same
    # moment cannot both pass the "another admin is left" check.
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('skriptor:admin-accounts'))"))


def _other_enabled_admins(db: Session, user_id: uuid.UUID) -> int:
    return db.execute(
        select(func.count())
        .select_from(User)
        .where(
            User.app_role == AppRole.admin,
            User.disabled.is_(False),
            User.deletion_requested_at.is_(None),
            User.id != user_id,
        )
    ).scalar_one()


def _stop_jobs(job_ids: list[str], *, revoke: bool) -> None:
    for job_id in job_ids:
        request_cancel_sync(job_id)  # the worker checks it between stages
        if revoke:
            celery_app.control.revoke(job_id)  # not started yet: never starts


def _addresses(db: Session, user: User) -> tuple[set[str], set[str]]:
    """Every e-mail address (current and earlier) and e-mail reference of the
    account that its audit rows may carry."""
    rows = db.execute(
        select(
            func.lower(AuditEvent.detail["email"].astext),
            AuditEvent.detail["email_ref"].astext,
        ).where(
            AuditEvent.actor_user_id == user.id,
            AuditEvent.event_type.in_(_OWN_ADDRESS_EVENTS),
            func.jsonb_typeof(AuditEvent.detail) == "object",
        )
    ).all()
    emails = {user.email.strip().lower()} | {e for e, _ in rows if e}
    refs = {r for _, r in rows if r} | {email_ref(e) for e in emails}
    return emails, refs


# ---- Phase 1 ----------------------------------------------------------------------
def request_user_erasure(
    user_id: uuid.UUID,
    *,
    by: ErasureBy,
    actor_id: uuid.UUID | None = None,
    meta: AuditMeta | None = None,
    inactive_before: datetime | None = None,
) -> int:
    """Phase 1. Idempotent: an account that is already being erased keeps its
    first request, and only its still active jobs are stopped again. Returns the
    number of jobs still running. Raises UserNotFound, LastActiveAdmin.

    ``inactive_before`` (retention): only an enabled, non-admin account whose last
    sign-in is older, checked under the row lock; NoLongerInactive otherwise."""
    now = datetime.now(UTC)
    with SyncSessionLocal() as db:
        user = db.execute(
            select(User).where(User.id == user_id).with_for_update()
        ).scalar_one_or_none()
        if user is None:
            raise UserNotFound(str(user_id))
        if inactive_before is not None and not (
            user.app_role == AppRole.user
            and not user.disabled
            and user.deletion_requested_at is None
            and user.last_activity_at < inactive_before
        ):
            raise NoLongerInactive(str(user_id))
        first = user.deletion_requested_at is None
        if first and user.app_role == AppRole.admin and not user.disabled:
            _lock_admin_accounts(db)
            if _other_enabled_admins(db, user.id) == 0:
                raise LastActiveAdmin(str(user_id))

        jobs = (
            db.execute(
                select(Job).where(Job.user_id == user_id, Job.status.in_(_ACTIVE)).with_for_update()
            )
            .scalars()
            .all()
        )
        job_ids = [str(j.id) for j in jobs]
        running = 0
        for job in jobs:
            if job.status in _NOT_STARTED:
                job.status = JobStatus.canceled
                job.stage = "canceled"
                job.finished_at = now
            else:
                running += 1

        detail = {
            "target": str(user_id),
            "by": by,
            "jobs_canceled": len(jobs) - running,
            "jobs_running": running,
        }
        if first:
            user.disabled = True
            user.deletion_requested_at = now
            user.deletion_requested_by = by
            db.add(
                audit_row(
                    event_type=USER_DELETION_REQUESTED,
                    actor_user_id=actor_id,
                    meta=meta,
                    detail=detail,
                )
            )
        db.commit()

    # After the commit, best effort: the account is already locked out (sign-in and
    # every request check deletion_requested_at), and phase 2 sets the cancel flags
    # of jobs still running and ends the sessions again before it deletes anything.
    try:
        _stop_jobs(job_ids, revoke=True)
        destroy_all_user_sessions_sync(str(user_id))
    except Exception as exc:  # noqa: BLE001 — Redis or the broker is unavailable
        log.warning("erasure_stop_failed", user_id=str(user_id), error=str(exc))
    if first:
        log_audit(USER_DELETION_REQUESTED, actor_user_id=actor_id, detail=detail)
    return running


# ---- Phase 2 ----------------------------------------------------------------------
def finish_user_erasure(user_id: uuid.UUID, *, now: datetime | None = None) -> ErasureResult:
    """Phase 2 (see the module docstring). Safe to call any time and from any
    process: it waits for running jobs and lets one finisher at a time work on
    an account. An account that no longer exists counts as erased."""
    now = now or datetime.now(UTC)
    with SyncSessionLocal() as db:
        try:
            # SET LOCAL with a bound value: set_config(..., is_local => true).
            db.execute(
                text("SELECT set_config('lock_timeout', :timeout, true)"),
                {"timeout": _LOCK_TIMEOUT},
            )
            user = db.execute(
                select(User).where(User.id == user_id).with_for_update()
            ).scalar_one_or_none()
        except OperationalError:  # lock timeout: another finisher holds the account
            return ErasureResult(done=False, reason="busy")
        if user is None:
            return ErasureResult(done=True)
        if user.deletion_requested_at is None:
            raise ValueError("the erasure of this account was not requested")

        cutoff = now - abandoned_after()
        running = [
            str(job.id)
            for job in db.execute(
                select(Job).where(Job.user_id == user_id, Job.status == JobStatus.running)
            ).scalars()
            if (job.started_at or job.updated_at) > cutoff
        ]
        if running:
            db.rollback()
            # Again, in case phase 1 could not set every cancel flag.
            try:
                _stop_jobs(running, revoke=False)
            except RedisError as exc:
                log.warning("erasure_cancel_failed", user_id=str(user_id), error=str(exc))
            return ErasureResult(done=False, reason="active_jobs", jobs=len(running))

        if user.app_role == AppRole.admin:
            _lock_admin_accounts(db)
            if _other_enabled_admins(db, user.id) == 0:
                db.rollback()
                log.warning("erasure_waits_for_another_admin", user_id=str(user_id))
                return ErasureResult(done=False, reason="last_admin")

        jobs = db.execute(
            select(func.count()).select_from(Job).where(Job.user_id == user_id)
        ).scalar_one()
        emails, refs = _addresses(db, user)
        by = user.deletion_requested_by

        # Objects first: if anything fails, the row (and the pending mark) stays.
        try:
            destroy_all_user_sessions_sync(str(user_id))
            for bucket, prefix in user_prefixes(user_id):
                minio_client.remove_prefix_strict(bucket, prefix)
        except (minio_client.StorageError, RedisError) as exc:
            db.rollback()
            log.warning("erasure_storage_failed", user_id=str(user_id), error=str(exc))
            return ErasureResult(done=False, reason="storage")

        pseudonymised = db.execute(
            _PSEUDONYMISE_AUDIT,
            {"uid": user_id, "emails": sorted(emails), "refs": sorted(refs)},
        ).rowcount
        db.execute(delete(User).where(User.id == user_id))  # jobs, artifacts cascade
        # Same transaction: a restored backup must not bring the account back for good.
        db.execute(entry_statement("user", user_id))
        detail = {
            "target": str(user_id),
            "by": by,
            "jobs": jobs,
            "audit_pseudonymised": pseudonymised,
        }
        db.add(audit_row(event_type=USER_DELETED, detail=detail))
        db.commit()

    try:
        forget_user_counters(sync_ratelimit_redis(), user_id=str(user_id), refs=refs)
    except RedisError as exc:  # they expire on their own (lockout window, one hour)
        log.warning("erasure_counters_left", user_id=str(user_id), error=str(exc))
    log_audit(USER_DELETED, detail=detail)
    return ErasureResult(done=True, jobs=jobs)


def erase_user(
    user_id: uuid.UUID,
    *,
    by: ErasureBy,
    actor_id: uuid.UUID | None = None,
    meta: AuditMeta | None = None,
) -> ErasureResult:
    """Both phases: request, then finish at once if nothing is running."""
    request_user_erasure(user_id, by=by, actor_id=actor_id, meta=meta)
    return finish_user_erasure(user_id)


def pending_erasures(db: Session, *, limit: int = 100) -> list[uuid.UUID]:
    """Accounts whose erasure is pending, oldest request first."""
    return list(
        db.execute(
            select(User.id)
            .where(User.deletion_requested_at.is_not(None))
            .order_by(User.deletion_requested_at)
            .limit(limit)
        ).scalars()
    )


def finish_pending_erasures(*, limit: int = 100) -> dict[str, int]:
    """Phase 2 for every pending erasure (maintenance service, CLI). Runs in
    every retention mode: erasures are explicit, not time-based."""
    with SyncSessionLocal() as db:
        user_ids = pending_erasures(db, limit=limit)
    counts = {"finished": 0, "pending": 0}
    for user_id in user_ids:
        try:
            result = finish_user_erasure(user_id)
        except Exception:  # noqa: BLE001 — one broken account must not stop the others
            log.exception("erasure_finish_failed", user_id=str(user_id))
            counts["pending"] += 1
            continue
        counts["finished" if result.done else "pending"] += 1
    return counts
