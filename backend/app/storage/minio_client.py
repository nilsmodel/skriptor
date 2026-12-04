"""MinIO / S3 storage helpers.

Clients:
  * internal  — talks to minio:9000 (server-side ops: stat, get, put, remove)
  * presign   — signs URLs for the PUBLIC host (s3.localhost) so the browser can
                upload/download directly, bypassing the API for large files.
  * probe     — fail-fast client for the readiness check (/api/readyz).

Presigning is an offline operation, so the presign client never needs to resolve
the public host.

Deletion, listing and lifecycle helpers at the end of the module are strict:
they retry transient failures and then raise ``StorageError`` instead of
swallowing it, so callers change database rows only after the objects are gone.
They are idempotent: an object or bucket that does not exist counts as deleted.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Literal, TypeVar

import certifi
import urllib3
from anyio import CapacityLimiter, to_thread
from minio import Minio
from minio.commonconfig import ENABLED, Filter
from minio.deleteobjects import DeleteObject
from minio.error import MinioException, S3Error
from minio.lifecycleconfig import Expiration, LifecycleConfig, Rule
from urllib3.exceptions import HTTPError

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


# ---- Readiness probe (/api/readyz) ----------------------------------------
# internal_client() keeps minio-py's defaults (5 min timeouts, 5 retries): a hung
# MinIO would hold a probe thread for minutes. The probe client fails fast instead,
# and its own limiter caps the probe threads, so a flood of (public) readyz calls
# never takes slots of the shared threadpool that uploads and downloads use.
_PROBE_TIMEOUT = urllib3.Timeout(connect=2.0, read=2.0)
_PROBE_LIMITER = CapacityLimiter(2)


class BucketMissing(Exception):
    pass


@lru_cache
def _probe_client() -> Minio:
    return Minio(
        settings.minio_endpoint_internal,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=settings.minio_secure_internal,
        region=settings.minio_region,
        http_client=urllib3.PoolManager(
            timeout=_PROBE_TIMEOUT,
            retries=False,
            maxsize=2,
            # CA handling as in minio-py's default client (internal_client).
            cert_reqs="CERT_REQUIRED",
            ca_certs=os.environ.get("SSL_CERT_FILE") or certifi.where(),
        ),
    )


def ping() -> None:
    """Raise unless MinIO answers, accepts the credentials and both buckets exist.

    One signed HEAD per bucket (the region is configured, so no location lookup).
    """
    client = _probe_client()
    for bucket in (settings.minio_bucket_uploads, settings.minio_bucket_transcripts):
        if not client.bucket_exists(bucket):
            raise BucketMissing(bucket)


async def ping_async() -> None:
    """``ping`` in a worker thread (minio-py blocks), at most two at a time.

    Deliberately no timeout around the await: a cancelled wait would free the
    limiter slot while the thread runs on. The client timeouts bound the thread.
    """
    await to_thread.run_sync(ping, limiter=_PROBE_LIMITER)


def ensure_buckets() -> None:
    """Log a clear error when a bucket is missing; never raises (the upload itself
    then fails). Creating buckets is minio-init's job: the app's bucket-scoped
    service user may not, so a missing bucket means minio-init has not run."""
    client = internal_client()
    for bucket in (settings.minio_bucket_uploads, settings.minio_bucket_transcripts):
        try:
            if not client.bucket_exists(bucket):
                log.error(
                    "bucket_missing",
                    bucket=bucket,
                    hint="minio-init creates the buckets: docker compose up minio-init",
                )
        except S3Error as exc:  # noqa: PERF203
            log.warning("bucket_check_failed", bucket=bucket, error=str(exc))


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
    # Transcripts must not outlive their deletion in the browser's disk cache (the
    # job page reads the preview straight from object storage).
    extra = {"response-cache-control": "no-store"}
    if download_name:
        safe = _safe_disposition_name(download_name)
        extra["response-content-disposition"] = f'attachment; filename="{safe}"'
    return presign_client().presigned_get_object(
        bucket,
        key,
        expires=timedelta(seconds=expires or settings.download_url_ttl),
        response_headers=extra,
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


class ObjectGone(Exception):
    """The object or its bucket does not exist (any more): deleted by retention, a
    lifecycle rule or by hand."""


def open_object(bucket: str, key: str):
    """Return a streamable urllib3 response (caller must close + release_conn).
    Raises ObjectGone when the object does not exist."""
    try:
        return internal_client().get_object(bucket, key)
    except S3Error as exc:
        if exc.code in _GONE_CODES:
            raise ObjectGone(bucket) from None
        raise


def object_exists(bucket: str, key: str) -> bool:
    """Whether an object exists: False when it or its bucket is gone, StorageError
    when storage cannot tell (unreachable, access denied)."""

    def _stat() -> bool:
        try:
            internal_client().stat_object(bucket, key)
        except S3Error as exc:
            if exc.code in _GONE_CODES:
                return False
            raise
        return True

    return _retrying("stat_object", _stat)


def put_bytes(
    bucket: str, key: str, data: bytes, content_type: str = "application/octet-stream"
) -> int:
    import io

    internal_client().put_object(
        bucket, key, io.BytesIO(data), length=len(data), content_type=content_type
    )
    return len(data)


# ---- Strict deletion, listing and lifecycle (retention, erasure) ------------
class StorageError(RuntimeError):
    """Object storage failed, also after retries. Nothing about the outcome is
    assured: callers keep their database rows and try again later."""


_T = TypeVar("_T")
_ATTEMPTS = 3
_BACKOFF_SECONDS = 0.5
# Passes of list + delete in remove_prefix_strict. A second pass catches objects
# written while the first one ran (e.g. a worker uploading a transcript).
_PREFIX_PASSES = 3
# S3 error codes that a retry cannot fix.
_PERMANENT_CODES = frozenset(
    {
        "AccessDenied",
        "AllAccessDisabled",
        "InvalidAccessKeyId",
        "InvalidBucketName",
        "SignatureDoesNotMatch",
    }
)
_GONE_CODES = frozenset({"NoSuchKey", "NoSuchBucket"})


class _DeleteFailed(Exception):
    """remove_objects reported per-object errors (retried like a failed call)."""


def _retrying(op: str, fn: Callable[[], _T]) -> _T:
    last: Exception | None = None
    for attempt in range(_ATTEMPTS):
        try:
            return fn()
        except S3Error as exc:
            if exc.code in _PERMANENT_CODES:
                raise StorageError(f"{op}: {exc.code}") from exc
            last = exc
        except (MinioException, HTTPError, OSError, _DeleteFailed) as exc:
            last = exc
        if attempt + 1 < _ATTEMPTS:
            time.sleep(_BACKOFF_SECONDS * 2**attempt)
    raise StorageError(f"{op} failed after {_ATTEMPTS} attempts: {last}") from last


def _check_prefix(prefix: str) -> None:
    """Deletion is scoped to one user or one job: ``<area>/<id>/...``, never a
    whole bucket or a whole top-level folder."""
    parts = prefix.split("/")
    if not prefix.endswith("/") or len(parts) < 3 or any(p in ("", ".", "..") for p in parts[:-1]):
        raise ValueError(f"refusing to delete objects under {prefix!r}")


def _list_names(client: Minio, bucket: str, prefix: str) -> list[str]:
    try:
        return [
            o.object_name
            for o in client.list_objects(bucket, prefix=prefix, recursive=True)
            if o.object_name and not o.is_dir
        ]
    except S3Error as exc:
        if exc.code == "NoSuchBucket":
            return []
        raise


def _delete_names(client: Minio, bucket: str, names: list[str]) -> None:
    # remove_objects is lazy: the deletion happens while its error iterator is consumed.
    errors = [
        err
        for err in client.remove_objects(bucket, (DeleteObject(n) for n in names))
        if err.code not in _GONE_CODES
    ]
    if errors:
        raise _DeleteFailed(f"{len(errors)} object(s) not deleted: {errors[0].code}")


def remove_prefix_strict(bucket: str, prefix: str) -> int:
    """Delete every object under ``prefix`` (``uploads/<user>/`` and the like) and
    make sure none is left. Returns the number of objects deleted; raises
    StorageError when storage fails or objects keep appearing."""
    _check_prefix(prefix)
    client = internal_client()
    deleted: set[str] = set()
    for _ in range(_PREFIX_PASSES):
        names = _retrying("list_objects", lambda: _list_names(client, bucket, prefix))
        if not names:
            return len(deleted)
        _retrying("remove_objects", lambda names=names: _delete_names(client, bucket, names))
        deleted.update(names)
    raise StorageError(f"objects keep appearing under the prefix (bucket {bucket})")


def remove_object(bucket: str, key: str) -> None:
    """Delete one object; a missing object or bucket counts as deleted."""

    def _remove() -> None:
        try:
            internal_client().remove_object(bucket, key)
        except S3Error as exc:
            if exc.code not in _GONE_CODES:
                raise

    _retrying("remove_object", _remove)


@dataclass(frozen=True)
class StoredObject:
    key: str
    size: int
    last_modified: datetime | None


def iter_objects(
    bucket: str, prefix: str, *, older_than: datetime | None = None
) -> Iterator[StoredObject]:
    """The objects under ``prefix`` (recursive, in key order). With ``older_than``
    only objects last written before it; objects of unknown age are skipped then,
    so a caller deleting by age never touches one that may still be in flight.
    A failed listing resumes after the last key; StorageError after retries."""
    client = internal_client()
    after: str | None = None
    failures = 0
    while True:
        try:
            for obj in client.list_objects(
                bucket, prefix=prefix, recursive=True, start_after=after
            ):
                if not obj.object_name or obj.is_dir:
                    continue
                after = obj.object_name
                if older_than is not None and (
                    obj.last_modified is None or obj.last_modified >= older_than
                ):
                    continue
                yield StoredObject(obj.object_name, obj.size or 0, obj.last_modified)
            return
        except S3Error as exc:
            if exc.code == "NoSuchBucket":
                return
            if exc.code in _PERMANENT_CODES:
                raise StorageError(f"list_objects: {exc.code}") from exc
            last: Exception = exc
        except (MinioException, HTTPError, OSError) as exc:
            last = exc
        failures += 1
        if failures >= _ATTEMPTS:
            raise StorageError(f"list_objects failed after {_ATTEMPTS} attempts: {last}") from last
        time.sleep(_BACKOFF_SECONDS * 2 ** (failures - 1))


# Skriptor's lifecycle (ILM) rules: a backstop behind the app's own deletion
# (app/privacy/retention.py). One rule per area prefix ("uploads/",
# "transcripts/"), so both areas can also share one bucket. Within a bucket the
# app owns the whole configuration: rules added by hand are replaced.
LIFECYCLE_RULE_ID = "skriptor-retention"
LifecycleStatus = Literal["ok", "missing", "drift", "error"]
# {prefix: expiry days}; empty = the bucket has no lifecycle rule at all.
LifecycleRules = Mapping[str, int]


def lifecycle_rule_id(prefix: str) -> str:
    return f"{LIFECYCLE_RULE_ID}-{prefix.strip('/')}"


def lifecycle_config(rules: LifecycleRules) -> LifecycleConfig:
    """Objects under each prefix expire that many days after they were written."""
    if not rules:
        raise ValueError("a lifecycle configuration needs at least one rule")
    if any(days < 1 for days in rules.values()):
        raise ValueError("lifecycle expiry needs at least one day")
    return LifecycleConfig(
        [
            Rule(
                ENABLED,
                rule_filter=Filter(prefix=prefix),
                rule_id=lifecycle_rule_id(prefix),
                expiration=Expiration(days=days),
            )
            for prefix, days in sorted(rules.items())
        ]
    )


def lifecycle_state(config: LifecycleConfig | None, rules: LifecycleRules) -> LifecycleStatus:
    """Compare a bucket's lifecycle configuration with the wanted one: exactly
    Skriptor's rules, or no rule at all (empty ``rules``)."""
    present = list(config.rules) if config is not None else []
    if not rules:
        return "ok" if not present else "drift"
    if not present:
        return "missing"
    found: dict[str, int | None] = {}
    for rule in present:
        prefix = rule.rule_filter.prefix if rule.rule_filter is not None else None
        if (
            prefix is None
            or prefix in found
            or rule.rule_id != lifecycle_rule_id(prefix)
            or rule.status != ENABLED
            or rule.expiration is None
        ):
            return "drift"
        found[prefix] = rule.expiration.days
    return "ok" if found == dict(rules) else "drift"


def get_lifecycle_status(bucket: str, rules: LifecycleRules) -> LifecycleStatus:
    try:
        config = _retrying(
            "get_bucket_lifecycle", lambda: internal_client().get_bucket_lifecycle(bucket)
        )
    except StorageError as exc:
        log.warning("lifecycle_status_failed", bucket=bucket, error=str(exc))
        return "error"
    except ValueError as exc:
        # minio-py cannot parse some valid rules written by other tools: the legacy
        # <Rule><Prefix> form without <Filter>, or an empty <Filter/> (aws-cli
        # "Filter": {}). They are not Skriptor's: reconcile_lifecycle replaces them.
        log.warning("lifecycle_unparsable", bucket=bucket, error=type(exc).__name__)
        return "drift"
    return lifecycle_state(config, rules)


def reconcile_lifecycle(bucket: str, rules: LifecycleRules) -> LifecycleStatus:
    """Make Skriptor's rules the bucket's only lifecycle rules, or remove every
    rule for empty ``rules``. Rules added by hand are replaced. Returns "ok";
    raises StorageError."""
    if get_lifecycle_status(bucket, rules) == "ok":
        return "ok"
    client = internal_client()
    if not rules:
        _retrying("delete_bucket_lifecycle", lambda: client.delete_bucket_lifecycle(bucket))
    else:
        config = lifecycle_config(rules)
        _retrying("set_bucket_lifecycle", lambda: client.set_bucket_lifecycle(bucket, config))
    return "ok"
