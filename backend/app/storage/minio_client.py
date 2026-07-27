"""MinIO / S3 storage helpers.

Two clients:
  * internal  — talks to minio:9000 (server-side ops: stat, get, put, remove)
  * presign   — signs URLs for the PUBLIC host (s3.localhost) so the browser can
                upload/download directly, bypassing the API for large files.

Presigning is an offline operation, so the presign client never needs to resolve
the public host.
"""

from __future__ import annotations

from datetime import timedelta
from functools import lru_cache

from minio import Minio
from minio.error import S3Error

from app.config import settings
from app.logging_config import get_logger

log = get_logger(__name__)


def _public_host() -> tuple[str, bool]:
    ep = settings.minio_public_endpoint
    secure = ep.startswith("https://")
    host = ep.split("://", 1)[-1]
    return host, secure


@lru_cache
def internal_client() -> Minio:
    return Minio(
        settings.minio_endpoint_internal,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=settings.minio_secure_internal,
        region=settings.minio_region,
    )


@lru_cache
def presign_client() -> Minio:
    host, secure = _public_host()
    return Minio(
        host,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=secure,
        region=settings.minio_region,
    )


def ensure_buckets() -> None:
    client = internal_client()
    for bucket in (settings.minio_bucket_uploads, settings.minio_bucket_transcripts):
        try:
            if not client.bucket_exists(bucket):
                client.make_bucket(bucket)
        except S3Error as exc:  # noqa: PERF203
            log.warning("ensure_bucket_failed", bucket=bucket, error=str(exc))


def presigned_put(bucket: str, key: str, expires: int | None = None) -> str:
    return presign_client().presigned_put_object(
        bucket, key, expires=timedelta(seconds=expires or settings.upload_url_ttl)
    )


def _safe_disposition_name(name: str) -> str:
    # Strip CR/LF and quotes; keep a conservative ASCII set to avoid header injection.
    import re

    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", name.replace("\r", "").replace("\n", ""))
    return cleaned[:200] or "transcript"


def presigned_get(
    bucket: str, key: str, expires: int | None = None, download_name: str | None = None
) -> str:
    extra = {}
    if download_name:
        safe = _safe_disposition_name(download_name)
        extra["response-content-disposition"] = f'attachment; filename="{safe}"'
    return presign_client().presigned_get_object(
        bucket,
        key,
        expires=timedelta(seconds=expires or settings.download_url_ttl),
        response_headers=extra or None,
    )


def stat_size(bucket: str, key: str) -> int | None:
    """Return object size in bytes, or None if it does not exist."""
    try:
        return internal_client().stat_object(bucket, key).size
    except S3Error:
        return None


def get_bytes(bucket: str, key: str) -> bytes:
    resp = internal_client().get_object(bucket, key)
    try:
        return resp.read()
    finally:
        resp.close()
        resp.release_conn()


def fget(bucket: str, key: str, dest_path: str) -> None:
    internal_client().fget_object(bucket, key, dest_path)


class ObjectTooLarge(Exception):
    pass


def fget_capped(bucket: str, key: str, dest_path: str, max_bytes: int) -> int:
    """Stream an object to disk, aborting (and cleaning up) if it exceeds max_bytes.

    Enforces the size cap at DOWNLOAD time, closing the presigned-PUT re-upload
    TOCTOU window where the API's pre-enqueue HEAD check could be bypassed.
    """
    resp = internal_client().get_object(bucket, key)
    written = 0
    try:
        with open(dest_path, "wb") as fh:
            for chunk in resp.stream(1024 * 1024):
                written += len(chunk)
                if written > max_bytes:
                    raise ObjectTooLarge(f"object exceeds {max_bytes} bytes")
                fh.write(chunk)
    finally:
        resp.close()
        resp.release_conn()
    return written


def fput(
    bucket: str, key: str, src_path: str, content_type: str = "application/octet-stream"
) -> None:
    internal_client().fput_object(bucket, key, src_path, content_type=content_type)


def open_object(bucket: str, key: str):
    """Return a streamable urllib3 response (caller must close + release_conn)."""
    return internal_client().get_object(bucket, key)


def put_bytes(
    bucket: str, key: str, data: bytes, content_type: str = "application/octet-stream"
) -> int:
    import io

    internal_client().put_object(
        bucket, key, io.BytesIO(data), length=len(data), content_type=content_type
    )
    return len(data)


def remove_prefix(bucket: str, prefix: str) -> None:
    client = internal_client()
    try:
        objects = client.list_objects(bucket, prefix=prefix, recursive=True)
        for obj in objects:
            client.remove_object(bucket, obj.object_name)
    except S3Error as exc:
        log.warning("remove_prefix_failed", bucket=bucket, prefix=prefix, error=str(exc))
