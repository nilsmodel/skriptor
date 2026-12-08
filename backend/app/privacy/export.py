"""Data export (Art. 15 and 20 GDPR) of one account, as a ZIP archive:

- ``transcripts/<job id>/result.<kind>``: every transcript still stored;
- ``account.json``: the account record, without the password hash and the
  TOTP secret (they only serve the sign-in);
- ``jobs.json``: every job with filename, status, settings, timestamps, the
  deletion dates and its transcript list (a transcript that could not be read
  is listed with the reason instead of a file);
- ``audit_events.json``: the audit rows the account itself caused, with IP
  address and user agent as far as they are still stored. Failed sign-ins and
  lockouts leave both out: whoever typed the account's e-mail address there may
  have been someone else (decision of the design review; the operator answers
  such questions individually);
- ``account_events.json``: what admins did to the account (``detail.target``)
  and their reads of its transcripts (``detail.owner``), without the admin's
  identity or network data;
- ``README.txt`` (German and English): what is included, the formats, what is
  not included, and the transcripts that are missing.

Source media are never included (they can be gigabytes; retention deletes them
once the job has ended). The archive is built while it is sent: zipfile writes into a small
buffer that goes out chunk by chunk, so there is no temporary file and at most
one transcript is held in memory.

Handing it out takes two requests, so a cross-site link cannot trigger it (the
session cookie is SameSite=Lax and travels along on a top-level navigation):
``POST`` (session and CSRF token) counts the hourly limit and issues a random
single-use token for ``EXPORT_TOKEN_TTL`` seconds; ``GET`` with that token in
the path and the same signed-in account streams the archive. Redis keeps only a
hash of the token.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import uuid
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from fastapi.responses import StreamingResponse
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.audit import LOGIN_FAILURE, LOGIN_LOCKED
from app.config import settings
from app.logging_config import get_logger
from app.models import AppRole, AuditEvent, Job, User
from app.privacy import policy
from app.redis_client import session_redis
from app.runtime_settings import get_effective_retention
from app.storage import minio_client

log = get_logger("privacy.export")

# A token is valid this long after POST; the browser follows it at once.
EXPORT_TOKEN_TTL = 60
# Exports per hour: an account of its own data, an admin of other accounts.
EXPORT_RATE_PER_HOUR = 5
ADMIN_EXPORT_RATE_PER_HOUR = 30
EXPORT_RATE_DETAIL = "Stündliches Limit für Datenexporte erreicht. Bitte später erneut versuchen."
# A transcript is read into memory before it goes into the archive (a broken read
# must not leave a truncated file); larger ones are listed as missing instead.
MAX_ARTIFACT_BYTES = 256 * 1024**2
_TOKEN_PREFIX = "export:"  # nosec B105  # Redis key prefix, not a secret  # noqa: S105
# Audit rows whose network data may belong to someone else (see the docstring).
_FOREIGN_NETWORK_EVENTS = frozenset({LOGIN_FAILURE, LOGIN_LOCKED})
# Why a transcript is not in the archive (jobs.json "unavailable", README).
_UNAVAILABLE_TEXT = {
    "gone": ("nicht mehr im Speicher vorhanden", "no longer in storage"),
    "storage_error": ("Speicher nicht lesbar (Export bitte wiederholen)", "storage unreadable"),
    "too_large": ("zu groß für den Export (einzeln herunterladen)", "too large for the export"),
}


# ---- Single-use tokens ------------------------------------------------------------
@dataclass(frozen=True)
class ExportGrant:
    requester: str  # the account that asked (the subject itself, or an admin)
    subject: str  # whose data


def _token_key(token: str) -> str:
    return _TOKEN_PREFIX + hashlib.sha256(token.encode()).hexdigest()


async def issue_token(*, requester: uuid.UUID, subject: uuid.UUID) -> str:
    token = secrets.token_urlsafe(32)
    payload = json.dumps({"requester": str(requester), "subject": str(subject)})
    await session_redis().set(_token_key(token), payload, ex=EXPORT_TOKEN_TTL)
    return token


async def redeem_token(token: str) -> ExportGrant | None:
    """The grant of a token, which is spent by this call; None if unknown or expired."""
    raw = await session_redis().getdel(_token_key(token))
    if not raw:
        return None
    data = json.loads(raw)
    return ExportGrant(requester=data["requester"], subject=data["subject"])


# ---- Collecting -------------------------------------------------------------------
@dataclass
class ArtifactRef:
    path: str  # inside the archive
    object_key: str
    size: int
    entry: dict[str, Any]  # its entry in jobs.json (completed while streaming)


@dataclass
class ExportBundle:
    subject_id: uuid.UUID
    email: str
    generated_at: datetime
    account: dict[str, Any]
    jobs: list[dict[str, Any]]
    audit_events: list[dict[str, Any]]
    account_events: list[dict[str, Any]]
    artifacts: list[ArtifactRef] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        return {"jobs": len(self.jobs), "artifacts": len(self.artifacts)}


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _value(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


def _audit_entry(row: AuditEvent, *, network: bool) -> dict[str, Any]:
    entry: dict[str, Any] = {"ts": _iso(row.ts), "event_type": row.event_type}
    if network:
        redacted = row.event_type in _FOREIGN_NETWORK_EVENTS
        entry.update(
            source_ip=None if redacted else row.source_ip,
            user_agent=None if redacted else row.user_agent,
            # A request id can come from the client (X-Request-ID): withheld alike.
            request_id=None if redacted else row.correlation_id,
        )
        if redacted and (row.source_ip or row.user_agent):
            entry["network_data_withheld"] = True
    entry["detail"] = row.detail
    return entry


async def collect(db: AsyncSession, subject_id: uuid.UUID) -> ExportBundle | None:
    """Everything the export contains except the transcripts' content. None when
    the account does not exist (any more)."""
    user = await db.get(User, subject_id)
    if user is None:
        return None
    eff = await get_effective_retention(db)
    account = {
        "id": str(user.id),
        "email": user.email,
        "email_verified": user.email_verified,
        "display_name": user.display_name,
        "role": _value(user.app_role),
        "identity_provider": _value(user.identity_provider),
        "external_issuer": user.external_issuer,
        "external_subject": user.external_subject,
        "created_at": _iso(user.created_at),
        "updated_at": _iso(user.updated_at),
        "last_login_at": _iso(user.last_login_at),
        "last_activity_at": _iso(user.last_activity_at),
        "totp_enabled": user.totp_enabled,
        "must_change_password": user.must_change_password,
        "disabled": user.disabled,
        "approval_status": _value(user.approval_status),
        "notify_on_completion": user.notify_on_completion,
        "deletion_requested_at": _iso(user.deletion_requested_at),
        "deletion_requested_by": user.deletion_requested_by,
        "inactive_deletion_after": _iso(
            policy.inactive_deletion_date(
                eff,
                last_activity_at=user.last_activity_at,
                is_admin=user.app_role == AppRole.admin,
                disabled=user.disabled,
                deletion_pending=user.deletion_requested_at is not None,
            )
        ),
    }

    jobs_rows = (
        (
            await db.execute(
                select(Job)
                .where(Job.user_id == subject_id)
                .options(selectinload(Job.artifacts))
                .order_by(Job.created_at, Job.id)
            )
        )
        .scalars()
        .all()
    )
    jobs: list[dict[str, Any]] = []
    artifacts: list[ArtifactRef] = []
    for job in jobs_rows:
        results_until, entry_until = policy.job_dates(
            eff,
            status=job.status,
            finished_at=job.finished_at,
            updated_at=job.updated_at,
            artifacts_purged_at=job.artifacts_purged_at,
        )
        job_artifacts: list[dict[str, Any]] = []
        for art in sorted(job.artifacts, key=lambda a: _value(a.kind)):
            kind = _value(art.kind)
            entry = {
                "kind": kind,
                "bytes": art.bytes,
                "created_at": _iso(art.created_at),
                "file": None,
            }
            job_artifacts.append(entry)
            artifacts.append(
                ArtifactRef(
                    path=f"transcripts/{job.id}/result.{kind}",
                    object_key=art.object_key,
                    size=art.bytes,
                    entry=entry,
                )
            )
        jobs.append(
            {
                "id": str(job.id),
                "original_filename": job.original_filename,
                "status": _value(job.status),
                "stage": job.stage,
                "progress": job.progress,
                "params": job.params,
                "detected_language": job.detected_language,
                "error": job.error,
                "created_at": _iso(job.created_at),
                "started_at": _iso(job.started_at),
                "finished_at": _iso(job.finished_at),
                "updated_at": _iso(job.updated_at),
                "media_purged_at": _iso(job.media_purged_at),
                "artifacts_purged_at": _iso(job.artifacts_purged_at),
                "artifacts_expire_at": _iso(results_until),
                "expires_at": _iso(entry_until),
                "artifacts": job_artifacts,
            }
        )

    own = (
        (
            await db.execute(
                select(AuditEvent)
                .where(AuditEvent.actor_user_id == subject_id)
                .order_by(AuditEvent.ts, AuditEvent.id)
            )
        )
        .scalars()
        .all()
    )
    by_others = (
        (
            await db.execute(
                select(AuditEvent)
                .where(
                    or_(
                        AuditEvent.detail["target"].astext == str(subject_id),
                        # An admin read one of the account's transcripts.
                        AuditEvent.detail["owner"].astext == str(subject_id),
                    ),
                    or_(
                        AuditEvent.actor_user_id.is_(None),
                        AuditEvent.actor_user_id != subject_id,
                    ),
                )
                .order_by(AuditEvent.ts, AuditEvent.id)
            )
        )
        .scalars()
        .all()
    )
    return ExportBundle(
        subject_id=user.id,
        email=user.email,
        generated_at=datetime.now(UTC),
        account=account,
        jobs=jobs,
        audit_events=[_audit_entry(r, network=True) for r in own],
        account_events=[_audit_entry(r, network=False) for r in by_others],
        artifacts=artifacts,
    )


# ---- Streaming --------------------------------------------------------------------
class _ChunkSink:
    """Write-only, unseekable file object. zipfile then writes data descriptors
    and never seeks back, so the archive can be sent while it is being built."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []

    def write(self, data: bytes) -> int:
        self._parts.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass

    def take(self) -> bytes:
        data = b"".join(self._parts)
        self._parts.clear()
        return data


class _TooLarge(Exception):
    pass


def _read_object(key: str) -> bytes:
    resp = minio_client.open_object(settings.minio_bucket_transcripts, key)
    try:
        buf = bytearray()
        for chunk in resp.stream(256 * 1024):
            buf += chunk
            if len(buf) > MAX_ARTIFACT_BYTES:
                raise _TooLarge
        return bytes(buf)
    finally:
        resp.close()
        resp.release_conn()


def _fetch(ref: ArtifactRef) -> tuple[bytes | None, str | None]:
    """(content, None), or (None, reason) when it cannot go into the archive."""
    if ref.size > MAX_ARTIFACT_BYTES:
        return None, "too_large"
    try:
        return _read_object(ref.object_key), None
    except minio_client.ObjectGone:
        return None, "gone"
    except _TooLarge:
        return None, "too_large"
    except Exception as exc:  # noqa: BLE001 — listed in the README, the rest goes on
        log.warning("export_artifact_unreadable", error=type(exc).__name__)
        return None, "storage_error"


def _json(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n").encode()


def _readme(bundle: ExportBundle, missing: list[tuple[ArtifactRef, str]]) -> bytes:
    when = bundle.generated_at.strftime("%Y-%m-%d %H:%M UTC")
    brand = settings.brand_name
    contact = settings.brand_support_email
    title = f"Datenexport aus {brand}"
    de = [
        title,
        "=" * len(title),
        f"Erstellt: {when}",
        f"Konto: {bundle.email} (ID {bundle.subject_id})",
        "",
        "Inhalt",
        "- account.json: Kontodaten (E-Mail-Adresse, Rolle, Anmeldeart, Zeitpunkte von",
        "  Anlage, letzter Anmeldung und Aktivität, 2FA an/aus, Benachrichtigungen,",
        "  Sperr- und Löschstatus).",
        "- jobs.json: alle Transkriptionsaufträge mit Dateiname, Status, Einstellungen,",
        "  erkannter Sprache, Fehlermeldung, Zeitpunkten und Löschdaten.",
        "- transcripts/<Auftrags-ID>/result.<Format>: die noch gespeicherten",
        "  Transkripte (txt, srt, vtt, tsv, json).",
        "- audit_events.json: Einträge des Sicherheitsprotokolls, die das Konto selbst",
        "  ausgelöst hat (Anmeldungen, Abmeldungen, Änderungen), mit IP-Adresse und",
        "  Browserkennung, soweit sie noch gespeichert sind.",
        "- account_events.json: Änderungen, die Administratoren am Konto vorgenommen",
        "  haben, und ihre Abrufe der Transkripte des Kontos (ohne Angaben zur Person",
        "  des Administrators).",
        "",
        "Nicht enthalten",
        "- Originalaufnahmen (Audio/Video): Sie werden nie exportiert (sie können",
        "  mehrere Gigabyte groß sein).",
        "- Passwort-Hash und 2FA-Schlüssel: Sie dienen nur der Anmeldung.",
        "- IP-Adresse, Browserkennung und Request-ID bei fehlgeschlagenen Anmeldungen",
        "  und Sperren (network_data_withheld): Sie können von Dritten stammen, die die",
        "  E-Mail-Adresse des Kontos eingegeben haben. Auskunft gibt der Betreiber.",
        "- Transkripte und Aufträge, die bereits gelöscht wurden (von Hand oder nach",
        "  Ablauf der Aufbewahrungsfrist).",
    ]
    en = [
        f"Data export from {brand}",
        "",
        f"Created: {when}. Account: {bundle.email} (ID {bundle.subject_id}).",
        "Contents: account.json (account record), jobs.json (all transcription jobs",
        "with filename, status, settings, timestamps and deletion dates),",
        "transcripts/<job id>/result.<format> (the transcripts still stored),",
        "audit_events.json (security log entries the account caused, with IP address",
        "and user agent where still stored), account_events.json (changes admins",
        "made to the account and their reads of its transcripts, without the",
        "admin's identity).",
        "Not included: source recordings (never exported, they can be gigabytes),",
        "password hash and 2FA secret, IP address, user agent and request id of",
        "failed sign-ins and lockouts (they may belong to someone who",
        "typed the account's e-mail address; ask the operator), data deleted before.",
        "Format: JSON in UTF-8, timestamps in UTC (ISO 8601).",
    ]
    if missing:
        de += ["", 'Fehlende Transkripte (in jobs.json unter "unavailable")']
        de += [f"- {ref.path}: {_UNAVAILABLE_TEXT[reason][0]}" for ref, reason in missing]
        en += ['Missing transcripts (see "unavailable" in jobs.json):']
        en += [f"- {ref.path}: {_UNAVAILABLE_TEXT[reason][1]}" for ref, reason in missing]
    de += ["", "Format: JSON in UTF-8, Zeitangaben in UTC (ISO 8601)."]
    if contact:
        de += ["", f"Fragen zu diesen Daten: {contact}"]
        en += [f"Questions about this data: {contact}"]
    return ("\n".join([*de, "", "-" * 72, "", *en]) + "\n").encode()


def iter_zip(bundle: ExportBundle) -> Iterator[bytes]:
    """The archive, chunk by chunk. Runs in the threadpool (Starlette iterates a
    sync generator there); it only reads object storage."""
    sink = _ChunkSink()
    stamp = bundle.generated_at.timetuple()[:6]

    def info(name: str) -> zipfile.ZipInfo:
        zinfo = zipfile.ZipInfo(name, date_time=stamp)
        zinfo.compress_type = zipfile.ZIP_DEFLATED
        zinfo.external_attr = 0o644 << 16
        return zinfo

    archive = zipfile.ZipFile(sink, mode="w", compression=zipfile.ZIP_DEFLATED)
    missing: list[tuple[ArtifactRef, str]] = []
    try:
        for ref in bundle.artifacts:
            content, reason = _fetch(ref)
            if content is None:
                ref.entry["unavailable"] = reason
                missing.append((ref, reason or "storage_error"))
                continue
            archive.writestr(info(ref.path), content)
            ref.entry["file"] = ref.path
            yield sink.take()
        archive.writestr(info("account.json"), _json(bundle.account))
        archive.writestr(info("jobs.json"), _json(bundle.jobs))
        archive.writestr(info("audit_events.json"), _json(bundle.audit_events))
        archive.writestr(info("account_events.json"), _json(bundle.account_events))
        archive.writestr(info("README.txt"), _readme(bundle, missing))
        archive.close()  # central directory
        yield sink.take()
    finally:
        # Client gone mid-way: nothing more is sent; drop the buffered rest.
        sink.take()


def filename(bundle: ExportBundle) -> str:
    brand = re.sub(r"[^a-z0-9]+", "-", settings.brand_name.lower()).strip("-") or "data"
    return f"{brand}-export-{str(bundle.subject_id)[:8]}-{bundle.generated_at:%Y%m%d}.zip"


def response(bundle: ExportBundle) -> StreamingResponse:
    return StreamingResponse(
        iter_zip(bundle),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename(bundle)}"',
            "Cache-Control": "no-store",
        },
    )
