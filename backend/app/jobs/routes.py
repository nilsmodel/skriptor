"""Job / transcription API: presigned uploads, enqueue, status, download, cancel."""

from __future__ import annotations

import os
import re
import tempfile
import uuid
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import (
    FOREIGN_ARTIFACT_ACCESSED,
    JOB_CANCELED,
    JOB_CREATED,
    JOB_DELETED,
    record_audit,
)
from app.auth.deps import active_user, require_csrf
from app.config import settings
from app.db import get_db
from app.jobs import repository as repo
from app.jobs.schemas import (
    ArtifactInfo,
    Capabilities,
    DownloadResponse,
    JobCreateRequest,
    JobListResponse,
    JobResponse,
    UploadRequest,
    UploadResponse,
)
from app.models import AppRole, Job, JobStatus, User
from app.privacy import erasure, policy
from app.redis_client import ratelimit_redis, request_cancel
from app.runtime_settings import get_effective_retention
from app.security.ratelimit import enforce_user_rate
from app.storage import minio_client
from app.tempfiles import UPLOAD_TMPDIR
from app.transcription.celery_app import QUEUE, celery_app

router = APIRouter(tags=["jobs"])

_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")
_TERMINAL = {JobStatus.succeeded, JobStatus.failed, JobStatus.canceled}
_ISSUED_PREFIX = "upl:"  # Redis marker for proxy-upload keys issued by create_upload


def _too_many_active() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=(
            f"Maximal {settings.max_active_jobs_per_user} unerledigte Aufträge gleichzeitig. "
            "Bitte warten, bis ein Auftrag abgeschlossen ist."
        ),
    )


def _storage_unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Der Speicher ist gerade nicht erreichbar. Bitte später erneut versuchen.",
    )


def _safe_ext(filename: str) -> str:
    m = _EXT_RE.search(filename or "")
    return m.group(0).lower() if m else ""


def _to_response(
    job: Job, artifacts: list | None = None, eff: policy.EffectiveRetention | None = None
) -> JobResponse:
    arts = artifacts if artifacts is not None else []
    results_until, entry_until = (None, None)
    if eff is not None:
        results_until, entry_until = policy.job_dates(
            eff,
            status=job.status,
            finished_at=job.finished_at,
            updated_at=job.updated_at,
            artifacts_purged_at=job.artifacts_purged_at,
        )
    return JobResponse(
        id=str(job.id),
        status=job.status,
        progress=job.progress,
        stage=job.stage,
        original_filename=job.original_filename,
        detected_language=job.detected_language,
        params=job.params,
        error=job.error,
        artifacts=[ArtifactInfo(kind=a.kind.value, bytes=a.bytes) for a in arts],
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        media_purged_at=job.media_purged_at,
        artifacts_purged_at=job.artifacts_purged_at,
        artifacts_expire_at=results_until,
        expires_at=entry_until,
    )


def _results_purged() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_410_GONE,
        detail="Die Ergebnisse wurden gemäß der Aufbewahrungsfrist gelöscht",
    )


def _object_gone() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_410_GONE, detail="Die Datei ist nicht mehr vorhanden"
    )


# Common audio + video containers ffmpeg can decode. Not exhaustive — any file
# with a decodable audio stream is accepted; validation happens server-side.
_ACCEPTED_MEDIA = [
    ".mp3",
    ".wav",
    ".m4a",
    ".aac",
    ".flac",
    ".ogg",
    ".oga",
    ".opus",
    ".wma",
    ".aiff",
    ".alac",
    ".mp4",
    ".mov",
    ".mkv",
    ".webm",
    ".avi",
    ".m4v",
    ".mpg",
    ".mpeg",
    ".wmv",
    ".flv",
    ".3gp",
    ".ts",
]


@router.get("/jobs/capabilities", response_model=Capabilities)
async def capabilities(_user: User = Depends(active_user)) -> Capabilities:
    return Capabilities(
        models=settings.allowed_models_list,
        default_model=settings.whisperx_default_model,
        formats=["srt", "vtt", "txt", "tsv", "json"],
        diarization_available=settings.diarization_available,
        max_upload_bytes=settings.max_upload_bytes,
        max_audio_seconds=settings.max_audio_seconds,
        accepted_media=_ACCEPTED_MEDIA,
        storage_proxy=settings.storage_proxy_mode,
    )


_UPLOAD_TMPDIR = UPLOAD_TMPDIR


# Exactly the shape create_upload issues: uploads/<user-uuid>/<upload-uuid>/source[.ext]
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_KEY_RE = re.compile(rf"uploads/(?P<uid>{_UUID})/{_UUID}/source(?:\.[a-z0-9]{{1,8}})?")


def _owns_key(user: User, key: str) -> bool:
    m = _KEY_RE.fullmatch(key)
    return m is not None and m.group("uid") == str(user.id)


@router.post("/uploads", response_model=UploadResponse)
async def create_upload(
    payload: UploadRequest,
    user: User = Depends(active_user),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> UploadResponse:
    if user.app_role != AppRole.admin:
        await enforce_user_rate("upload", user.id, settings.upload_rate_per_hour)
        # Refuse before a possibly multi-GB upload, not only at POST /jobs.
        limit = settings.max_active_jobs_per_user
        if limit and await repo.count_active_jobs(db, user.id) >= limit:
            raise _too_many_active()
    upload_id = uuid.uuid4()
    key = f"uploads/{user.id}/{upload_id}/source{_safe_ext(payload.filename)}"
    # minio-py is blocking (urllib3): every storage round-trip in an async route goes
    # through the threadpool so it cannot stall the single event loop.
    await run_in_threadpool(minio_client.ensure_buckets)

    if settings.storage_proxy_mode:
        # Single-origin/subpath: the browser PUTs to the API (cookie + CSRF), which
        # streams the body into MinIO. MinIO needs no external route.
        url = f"{settings.base_path}/api/uploads/blob?key={quote(key)}"
        # Only issued keys may be PUT, for the same lifetime as a presigned URL.
        await ratelimit_redis().set(f"{_ISSUED_PREFIX}{key}", "1", ex=settings.upload_url_ttl)
        return UploadResponse(
            upload_url=url, object_key=key, expires_in=settings.upload_url_ttl, proxy=True
        )

    url = minio_client.presigned_put(settings.minio_bucket_uploads, key)
    return UploadResponse(
        upload_url=url, object_key=key, expires_in=settings.upload_url_ttl, proxy=False
    )


@router.put("/uploads/blob", status_code=status.HTTP_204_NO_CONTENT)
async def upload_blob(
    request: Request,
    key: str = Query(..., max_length=1024),
    user: User = Depends(active_user),
    _csrf: None = Depends(require_csrf),
) -> Response:
    """Proxy upload: stream the request body to object storage (proxy mode only)."""
    if not settings.storage_proxy_mode:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nicht aktiv")
    if not _owns_key(user, key):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Ungültiger Objekt-Key")
    if not await ratelimit_redis().exists(f"{_ISSUED_PREFIX}{key}"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Upload-URL abgelaufen oder ungültig"
        )

    os.makedirs(_UPLOAD_TMPDIR, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=_UPLOAD_TMPDIR)
    os.close(fd)
    size = 0
    try:
        with open(tmp, "wb") as fh:
            async for chunk in request.stream():
                size += len(chunk)
                if size > settings.max_upload_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail="Datei überschreitet das Größenlimit",
                    )
                fh.write(chunk)
        # Not abandoned on cancel (anyio default), so the finally below never deletes
        # the temp file while fput is still reading it.
        await run_in_threadpool(minio_client.fput, settings.minio_bucket_uploads, key, tmp)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    # One PUT per issued key: a second one could put the recording back after its
    # job ended and retention deleted it.
    await ratelimit_redis().delete(f"{_ISSUED_PREFIX}{key}")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/jobs", response_model=JobResponse, status_code=status.HTTP_201_CREATED)
async def create_job(
    request: Request,
    payload: JobCreateRequest,
    user: User = Depends(active_user),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
    # Bounded like the DB column (String(255)): longer keys -> 422, not a DB error.
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=255),
) -> JobResponse:
    # Ownership + shape: only a key create_upload issued to this user is accepted.
    if not _owns_key(user, payload.object_key):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Ungültiger Objekt-Key")

    is_admin = user.app_role == AppRole.admin
    if not is_admin:
        await enforce_user_rate("job", user.id, settings.job_rate_per_hour)

    # HEAD re-check: object must exist and respect the size cap.
    size = await run_in_threadpool(
        minio_client.stat_size, settings.minio_bucket_uploads, payload.object_key
    )
    if size is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Upload nicht gefunden")
    if size > settings.max_upload_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Datei überschreitet das Größenlimit",
        )

    params = {
        "model": payload.model,
        "language": payload.language,
        "diarize": payload.diarize,
        "min_speakers": payload.min_speakers,
        "max_speakers": payload.max_speakers,
        "align": payload.align,
        "output_formats": payload.output_formats,
        # Only an explicit request is stored. None => the worker applies its own
        # WHISPERX_BATCH_SIZE at run time (device-specific; the API does not receive it).
        "batch_size": payload.batch_size,
    }
    if not is_admin and payload.batch_size and settings.user_max_batch_size:
        # GPU-memory guard: users may lower batch_size, not raise it past the cap.
        params["batch_size"] = min(payload.batch_size, settings.user_max_batch_size)

    try:
        job, created = await repo.create_job(
            db,
            user_id=user.id,
            object_key=payload.object_key,
            original_filename=payload.original_filename,
            params=params,
            idempotency_key=idempotency_key,
            max_active=0 if is_admin else settings.max_active_jobs_per_user,
        )
    except repo.ActiveJobLimit:
        raise _too_many_active() from None
    except repo.UploadAlreadyUsed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Diese Datei wurde bereits für einen Auftrag verwendet. Bitte erneut hochladen.",
        ) from None

    if created:
        # Persist queued state BEFORE enqueuing, so the worker's running-transition
        # can never be clobbered back to queued by a late API write (task_id is
        # deterministic == job.id).
        await repo.mark_queued(db, job, celery_task_id=str(job.id))
        celery_app.send_task("transcribe", args=[str(job.id)], task_id=str(job.id), queue=QUEUE)
        await record_audit(
            event_type=JOB_CREATED,
            actor_user_id=user.id,
            request=request,
            detail={"job_id": str(job.id), "model": payload.model, "diarize": payload.diarize},
        )

    return _to_response(job)


@router.get("/jobs", response_model=JobListResponse)
async def list_jobs(
    user: User = Depends(active_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    status_filter: JobStatus | None = Query(default=None, alias="status"),
    scope: str = Query(default="own", pattern="^(own|all)$"),
) -> JobListResponse:
    if scope == "all" and user.app_role != AppRole.admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Nur für Admins")
    jobs, total = await repo.list_jobs(
        db,
        user_id=user.id,
        is_admin=user.app_role == AppRole.admin,
        limit=limit,
        offset=offset,
        status=status_filter,
        all_users=(scope == "all"),
    )
    eff = await get_effective_retention(db)
    return JobListResponse(jobs=[_to_response(j, j.artifacts, eff) for j in jobs], total=total)


@router.get("/jobs/{job_id}", response_model=JobResponse)
async def get_job(
    job_id: str,
    user: User = Depends(active_user),
    db: AsyncSession = Depends(get_db),
) -> JobResponse:
    job = await repo.get_job(db, job_id, user_id=user.id, is_admin=user.app_role == AppRole.admin)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job nicht gefunden")
    return _to_response(job, job.artifacts, await get_effective_retention(db))


async def _audit_foreign_access(request: Request, user: User, job: Job, kind: str) -> None:
    """An admin reads another account's transcript: accountable, like an export."""
    if job.user_id != user.id:
        await record_audit(
            event_type=FOREIGN_ARTIFACT_ACCESSED,
            actor_user_id=user.id,
            request=request,
            detail={"job_id": str(job.id), "owner": str(job.user_id), "kind": kind},
        )


@router.get("/jobs/{job_id}/download/{kind}", response_model=DownloadResponse)
async def download_artifact(
    request: Request,
    job_id: str,
    kind: str,
    user: User = Depends(active_user),
    db: AsyncSession = Depends(get_db),
) -> DownloadResponse:
    job = await repo.get_job(db, job_id, user_id=user.id, is_admin=user.app_role == AppRole.admin)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job nicht gefunden")
    # Before the artifact lookup: retention deletes the artifact rows with the objects.
    if job.artifacts_purged_at is not None:
        raise _results_purged()
    artifact = next((a for a in job.artifacts if a.kind.value == kind), None)
    if artifact is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artefakt nicht gefunden")

    if settings.storage_proxy_mode:
        # Same-origin API URL that streams the object (cookie-authenticated); the
        # stream answers 410 itself when the object is gone.
        return DownloadResponse(
            url=f"{settings.base_path}/api/jobs/{job_id}/artifact/{kind}", expires_in=0
        )

    # The object may be gone while its row is not (a lifecycle rule, a deletion by
    # hand): 410 instead of a URL that only fails in the browser.
    try:
        exists = await run_in_threadpool(
            minio_client.object_exists, settings.minio_bucket_transcripts, artifact.object_key
        )
    except minio_client.StorageError:
        raise _storage_unavailable() from None
    if not exists:
        raise _object_gone()

    await _audit_foreign_access(request, user, job, kind)
    base = (job.original_filename or "transcript").rsplit(".", 1)[0]
    url = minio_client.presigned_get(
        settings.minio_bucket_transcripts,
        artifact.object_key,
        download_name=f"{base}.{kind}",
    )
    return DownloadResponse(url=url, expires_in=settings.download_url_ttl)


_ARTIFACT_CT = {
    "json": "application/json",
    "srt": "application/x-subrip",
    "vtt": "text/vtt",
    "txt": "text/plain; charset=utf-8",
    "tsv": "text/tab-separated-values",
}


@router.get("/jobs/{job_id}/artifact/{kind}")
async def stream_artifact(
    request: Request,
    job_id: str,
    kind: str,
    user: User = Depends(active_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """Proxy download: stream an artifact from object storage (proxy mode only)."""
    if not settings.storage_proxy_mode:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nicht aktiv")
    job = await repo.get_job(db, job_id, user_id=user.id, is_admin=user.app_role == AppRole.admin)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job nicht gefunden")
    if job.artifacts_purged_at is not None:
        raise _results_purged()
    artifact = next((a for a in job.artifacts if a.kind.value == kind), None)
    if artifact is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artefakt nicht gefunden")

    try:
        resp = await run_in_threadpool(
            minio_client.open_object, settings.minio_bucket_transcripts, artifact.object_key
        )
    except minio_client.ObjectGone:
        raise _object_gone() from None
    await _audit_foreign_access(request, user, job, kind)

    # StreamingResponse drives this sync generator via iterate_in_threadpool, so the
    # chunked MinIO reads already run off the event loop.
    def _iter():
        try:
            yield from resp.stream(64 * 1024)
        finally:
            resp.close()
            resp.release_conn()

    stem = re.sub(
        r"[^A-Za-z0-9._ -]", "_", (job.original_filename or "transcript").rsplit(".", 1)[0]
    )[:200]
    headers = {"Content-Disposition": f'attachment; filename="{stem or "transcript"}.{kind}"'}
    # FastAPI >= 0.118 tears down yield-dependencies only after the body is sent, so the
    # request's DB connection would stay checked out for the whole download. Everything
    # needed is loaded: hand the connection back to the pool before streaming.
    await db.close()
    return StreamingResponse(
        _iter(), media_type=_ARTIFACT_CT.get(kind, "application/octet-stream"), headers=headers
    )


@router.post("/jobs/{job_id}/cancel", response_model=JobResponse)
async def cancel_job(
    request: Request,
    job_id: str,
    user: User = Depends(active_user),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> JobResponse:
    job = await repo.get_job(db, job_id, user_id=user.id, is_admin=user.app_role == AppRole.admin)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job nicht gefunden")
    if job.status in _TERMINAL:
        return _to_response(job, job.artifacts, await get_effective_retention(db))

    await request_cancel(str(job.id))
    if job.status in (JobStatus.pending, JobStatus.queued):
        # Not started yet — revoke from the queue and finalize immediately.
        celery_app.control.revoke(str(job.id))
        job.status = JobStatus.canceled
        # The job's end: retention periods and the shown deletion date count from it.
        job.finished_at = func.now()
        await db.commit()
        # Both timestamps come from the database clock.
        await db.refresh(job, attribute_names=["finished_at", "updated_at"])
    # If running, the worker observes the cancel flag cooperatively.

    await record_audit(
        event_type=JOB_CANCELED,
        actor_user_id=user.id,
        request=request,
        detail={"job_id": str(job.id)},
    )
    return _to_response(job, job.artifacts, await get_effective_retention(db))


@router.delete("/jobs/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_job(
    request: Request,
    job_id: str,
    user: User = Depends(active_user),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> Response:
    job = await repo.get_job(db, job_id, user_id=user.id, is_admin=user.app_role == AppRole.admin)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job nicht gefunden")

    # Stop a still-running worker first. If it still uploads transcripts, it finds
    # the row gone and removes them again (app/transcription/tasks.py).
    if job.status not in _TERMINAL:
        await request_cancel(str(job.id))
        celery_app.control.revoke(str(job.id))

    # Objects first (only THIS job's; the source media stays while another job uses
    # the same upload), then the row: a storage error keeps the job, so nothing is
    # left behind without a row that points at it.
    keep_media = await repo.media_shared(db, job)
    try:
        await run_in_threadpool(
            erasure.remove_job_objects,
            job.user_id,
            job.id,
            job.input_key,
            keep_media=keep_media,
        )
    except minio_client.StorageError:
        raise _storage_unavailable() from None
    await repo.delete_job(db, job)
    await record_audit(
        event_type=JOB_DELETED,
        actor_user_id=user.id,
        request=request,
        detail={"job_id": str(job.id)},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
