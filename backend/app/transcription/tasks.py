"""Celery transcription task (worker only).

Loads the warm model at process init, then for each job: download -> validate ->
transcribe/align/diarize -> write artifacts. State transitions use SHORT-LIVED DB
sessions (never a connection held across the multi-minute/hour ML stages), so a
dropped idle connection can't strand a job. Terminal jobs are never re-run on
Celery redelivery, a run lease keeps a redelivered copy of a still-running job from
running twice (see lease.py), and CUDA-OOM is never auto-retried.

When a job ends whose owner is being erased (app/privacy/erasure.py), the worker
finishes that erasure right away instead of leaving it to the next
``finish_pending_erasures``. Transcripts of a job deleted while it ran are
removed, not left behind.

Data minimisation:

- At every end of a job (succeeded, failed, canceled; also a redelivered job
  that has already ended) the source media is deleted at once while retention
  is active and "delete on completion" is set (decision D7,
  ``retention.purge_media_on_completion``). A storage error leaves it to the
  retention run's ``media`` step.
- Completion e-mails go only to verified addresses of enabled accounts that
  did not switch them off, without the filename unless configured
  (app/notifications.py).
- A worker process removes copies of recordings that a killed predecessor
  left in TMPDIR (app/tempfiles.py).
"""

from __future__ import annotations

import os
import tempfile
import time
import uuid
from datetime import UTC, datetime

from celery.exceptions import SoftTimeLimitExceeded
from celery.signals import worker_process_init
from sqlalchemy import delete

from app.config import settings
from app.db import SyncSessionLocal
from app.logging_config import get_logger
from app.models import ArtifactKind, Job, JobStatus, TranscriptArtifact, User
from app.notifications import send_job_done_email
from app.privacy import erasure, retention
from app.redis_client import CANCEL_PREFIX, cancel_requested_sync, sync_control_redis
from app.storage import minio_client
from app.tempfiles import sweep_stale
from app.transcription import model_cache, pipeline, validate, writers
from app.transcription.celery_app import MAX_DELIVERIES, celery_app
from app.transcription.lease import JobLease

log = get_logger("worker.task")

_TERMINAL = {JobStatus.succeeded, JobStatus.failed, JobStatus.canceled}
_MAX_DELIVERIES = MAX_DELIVERIES  # poison-pill guard (celery_app.py)

# job.error is shown to the job owner in the UI, so only fixed German texts go there.
# Raw exception text (paths, endpoints, library internals) stays in the worker log.
_ERR_INTERNAL = (
    "Interner Fehler bei der Verarbeitung. Bitte erneut versuchen oder den "
    "Administrator kontaktieren."
)
_ERR_STORAGE = "Datei konnte nicht aus dem Objektspeicher geladen werden. Bitte erneut versuchen."
_ERR_OOM = "GPU-Speicher erschöpft (OOM). Bitte kleineres Modell oder kleinere batch_size wählen."


class StorageDownloadError(RuntimeError):
    pass


def _public_error(exc: Exception) -> str:
    if "out of memory" in str(exc).lower():
        return _ERR_OOM
    if isinstance(exc, StorageDownloadError):
        return _ERR_STORAGE
    return _ERR_INTERNAL


def _now() -> datetime:
    return datetime.now(UTC)


def _tmpdir() -> str:
    d = os.environ.get("TMPDIR") or tempfile.gettempdir()
    os.makedirs(d, exist_ok=True)
    return d


# A task's download in TMPDIR is at most this old while the task runs (Celery
# kills it at the hard time limit); older files belong to a killed predecessor.
def _stale_tmp_age() -> int:
    return settings.task_time_limit_seconds + 3600


@worker_process_init.connect
def _on_worker_init(**_kwargs) -> None:
    try:
        sweep_stale(_tmpdir(), _stale_tmp_age())
    except OSError:
        pass
    model_cache.warm_default()


# ---- short-lived DB helpers --------------------------------------------
def _update(job_id: str, **fields) -> None:
    with SyncSessionLocal() as db:
        job = db.get(Job, uuid.UUID(job_id))
        if job is None:
            return
        for k, v in fields.items():
            setattr(job, k, v)
        db.commit()


def _owner_being_erased(db, job: Job) -> uuid.UUID | None:
    user = db.get(User, job.user_id)
    return user.id if user is not None and user.deletion_requested_at is not None else None


def _purge_media(job_id: str) -> None:
    """The job has ended: delete its source media now if the retention policy
    says so (``retention.purge_media_on_completion``). Never fails the task."""
    try:
        if retention.purge_media_on_completion(uuid.UUID(job_id)):
            log.info("job_media_deleted", job_id=job_id)
    except Exception as exc:  # noqa: BLE001 — the retention run retries
        log.warning("job_media_delete_failed", job_id=job_id, error=type(exc).__name__)


def _finish_owner_erasure(user_id: uuid.UUID | None) -> None:
    """The job's owner is being erased and the erasure may have waited for this
    job: finish it now. Never fails the task; ``finish_pending_erasures`` (or a
    repeated admin delete) retries a failed attempt."""
    if user_id is None:
        return
    try:
        result = erasure.finish_user_erasure(user_id)
        log.info("owner_erasure_after_job", done=result.done, reason=result.reason)
    except Exception as exc:  # noqa: BLE001
        # Type only: the text of an SQL error may hold the person's addresses.
        log.error("owner_erasure_failed", error=type(exc).__name__)


def _remove_tmp(path: str | None) -> None:
    """Delete the worker's copy of the recording. Called before a job's end is
    recorded: the end may finish its owner's erasure, which must not leave the
    copy behind on the worker's disk."""
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def _discard_outputs(user_id: str, job_id: str) -> None:
    """The job row was deleted while the worker ran: its transcripts must not
    outlive it. On failure they are left to the cleanup of objects without a job
    and to the bucket lifecycle rule."""
    try:
        minio_client.remove_prefix_strict(
            settings.minio_bucket_transcripts, f"transcripts/{user_id}/{job_id}/"
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("discard_outputs_failed", job_id=job_id, error=str(exc))


def _begin(job_id: str) -> dict | None:
    """Transition to running and return job inputs, or None if it must not run."""
    leaving: uuid.UUID | None = None
    with SyncSessionLocal() as db:
        job = db.get(Job, uuid.UUID(job_id))
        if job is None:
            log.warning("job_missing", job_id=job_id)
            return None
        if job.status in _TERMINAL:
            # Redelivered after its end (e.g. the worker died right after finishing
            # it): never run again, but its media may still be there.
            log.info("job_already_terminal", job_id=job_id, status=job.status.value)
        elif cancel_requested_sync(job_id):
            job.status = JobStatus.canceled
            job.stage = "canceled"
            job.finished_at = _now()
            db.commit()
            leaving = _owner_being_erased(db, job)
        else:
            # Poison-pill guard: acks_late + reject_on_worker_lost redeliver a job whose
            # worker died natively (segfault/OOM-kill). Cap redeliveries so it can't loop.
            try:
                deliveries = sync_control_redis().incr(f"deliv:{job_id}")
                if deliveries == 1:
                    sync_control_redis().expire(f"deliv:{job_id}", 86400)
            except Exception:  # noqa: BLE001
                deliveries = 1
            if deliveries <= _MAX_DELIVERIES:
                job.status = JobStatus.running
                job.started_at = _now()
                job.progress = 5
                job.stage = "download"
                job.error = None
                db.commit()
                return {
                    "params": dict(job.params),
                    "user_id": str(job.user_id),
                    "input_key": job.input_key,
                }
            job.status = JobStatus.failed
            job.error = "Job wiederholt abgebrochen (möglicher Worker-Absturz)."
            job.stage = "failed"
            job.finished_at = _now()
            db.commit()
            log.warning("job_poison_pill", job_id=job_id, deliveries=deliveries)
            leaving = _owner_being_erased(db, job)
    # Ended before it ran (canceled, redelivered too often) or already earlier.
    _purge_media(job_id)
    _finish_owner_erasure(leaving)
    return None


# Placeholder address of SSO accounts without a verified e-mail (provisioning).
_PLACEHOLDER_DOMAIN = "@sso.local"


def _collect_notify(db, job: Job, status: str) -> dict | None:
    """Gather (email, filename) for a completion e-mail, or None if not applicable."""
    if not settings.notifications_enabled or status not in ("succeeded", "failed"):
        return None
    if job.started_at and job.finished_at:
        if (job.finished_at - job.started_at).total_seconds() < settings.notify_min_seconds:
            return None
    user = db.get(User, job.user_id)
    if user is None or not user.email:
        return None
    # No mail to an account an admin disabled or that is being erased, to one
    # that switched them off, or to an address nobody confirmed.
    if user.disabled or user.deletion_requested_at is not None:
        return None
    if not user.notify_on_completion or not user.email_verified:
        return None
    if user.email.lower().endswith(_PLACEHOLDER_DOMAIN):
        return None
    return {"email": user.email, "filename": job.original_filename}


def _finalize_success(
    job_id: str, language: str | None, produced: list[tuple[str, str, int]]
) -> bool:
    """Record the result; False when the job row no longer exists (deleted while
    it ran), so the caller removes the transcripts it just uploaded."""
    notify = None
    with SyncSessionLocal() as db:
        job = db.get(Job, uuid.UUID(job_id))
        if job is None:
            return False
        # Idempotent on redelivery: clear any artifacts from a previous run.
        db.execute(delete(TranscriptArtifact).where(TranscriptArtifact.job_id == job.id))
        job.output_keys = {kind: key for kind, key, _ in produced}
        for kind, key, size in produced:
            db.add(
                TranscriptArtifact(
                    job_id=job.id, kind=ArtifactKind(kind), object_key=key, bytes=size
                )
            )
        job.detected_language = (language or "")[:16] or None
        job.status = JobStatus.succeeded
        job.progress = 100
        job.stage = "done"
        job.finished_at = _now()
        db.commit()
        notify = _collect_notify(db, job, "succeeded")
        leaving = _owner_being_erased(db, job)
    _purge_media(job_id)
    if notify:
        send_job_done_email(
            notify["email"], job_id=job_id, filename=notify["filename"], status="succeeded"
        )
    _finish_owner_erasure(leaving)
    return True


def _finalize(job_id: str, status: JobStatus, error: str | None = None) -> None:
    notify = None
    with SyncSessionLocal() as db:
        job = db.get(Job, uuid.UUID(job_id))
        if job is None:
            return
        job.status = status
        job.error = error
        job.stage = status.value
        job.finished_at = _now()
        db.commit()
        notify = _collect_notify(db, job, status.value)
        leaving = _owner_being_erased(db, job)
    _purge_media(job_id)
    if notify:
        send_job_done_email(
            notify["email"], job_id=job_id, filename=notify["filename"], status=status.value
        )
    _finish_owner_erasure(leaving)


def _download_with_retry(key: str, dest: str, attempts: int = 3) -> None:
    last: Exception | None = None
    for i in range(attempts):
        try:
            # Enforce the byte cap at download time (defeats presigned re-upload TOCTOU).
            minio_client.fget_capped(
                settings.minio_bucket_uploads, key, dest, settings.max_upload_bytes
            )
            return
        except minio_client.ObjectTooLarge:
            raise  # not transient — do not retry
        except Exception as exc:  # noqa: BLE001 — transient storage/network
            last = exc
            time.sleep(2 * (i + 1))
    raise StorageDownloadError(f"Download aus dem Objektspeicher fehlgeschlagen: {last}")


@celery_app.task(name="transcribe", bind=True)
def transcribe(self, job_id: str) -> str:  # noqa: ARG001
    lease = JobLease(sync_control_redis(), job_id)
    if not lease.acquire():
        # Redelivered while a live worker still runs it (broker reconnect, restore).
        log.warning("job_duplicate_delivery", job_id=job_id)
        return "skipped"
    try:
        return _run(job_id)
    finally:
        lease.release()  # after finalize: a waiting copy then finds the job terminal


def _run(job_id: str) -> str:
    began = _begin(job_id)
    if began is None:
        return "skipped"
    params, user_id, input_key = began["params"], began["user_id"], began["input_key"]

    tmp_in: str | None = None
    try:
        suffix = os.path.splitext(input_key)[1] or ".bin"
        fd, tmp_in = tempfile.mkstemp(suffix=suffix, dir=_tmpdir())
        os.close(fd)
        _download_with_retry(input_key, tmp_in)

        _update(job_id, progress=10, stage="validate")
        validate.probe_duration(tmp_in)
        if cancel_requested_sync(job_id):
            raise pipeline.Cancelled()

        result, language = pipeline.run(
            tmp_in,
            params,
            progress=lambda p, s: _update(job_id, progress=p, stage=s),
            cancel=lambda: cancel_requested_sync(job_id),
        )

        formats = params.get("output_formats") or ["json"]
        produced = writers.write_and_upload(
            result, tmp_in, user_id=user_id, job_id=job_id, formats=formats
        )
        _remove_tmp(tmp_in)
        if not _finalize_success(job_id, language, produced):
            _discard_outputs(user_id, job_id)
            log.info("job_deleted_while_running", job_id=job_id)
            return "deleted"
        log.info("job_succeeded", job_id=job_id, artifacts=len(produced))
        return "succeeded"

    # Each end removes the recording's copy before it is recorded (_remove_tmp).
    except minio_client.ObjectTooLarge:
        _remove_tmp(tmp_in)
        _finalize(job_id, JobStatus.failed, "Datei überschreitet das Größenlimit.")
        return "failed"
    except pipeline.Cancelled:
        _remove_tmp(tmp_in)
        _finalize(job_id, JobStatus.canceled)
        return "canceled"
    except SoftTimeLimitExceeded:
        _remove_tmp(tmp_in)
        _finalize(job_id, JobStatus.failed, "Zeitlimit überschritten.")
        return "failed"
    except validate.InvalidAudio as exc:
        _remove_tmp(tmp_in)
        _finalize(job_id, JobStatus.failed, str(exc))
        return "failed"
    except Exception as exc:  # noqa: BLE001
        _remove_tmp(tmp_in)
        _finalize(job_id, JobStatus.failed, _public_error(exc))
        log.exception("job_failed", job_id=job_id)
        return "failed"
    finally:
        _remove_tmp(tmp_in)
        model_cache.release_transient_memory()
        try:
            sync_control_redis().delete(f"{CANCEL_PREFIX}{job_id}", f"deliv:{job_id}")
        except Exception as exc:  # noqa: BLE001 — both keys expire on their own (TTL)
            log.warning("job_keys_cleanup_failed", job_id=job_id, error=type(exc).__name__)
