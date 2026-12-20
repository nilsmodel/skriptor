"""Security/audit event logging.

``record_audit`` persists an event to ``audit_events`` in its own transaction (so
it survives even if the surrounding request later fails) and emits a structured
log line. Code that must not change data without its audit row (erasure) adds
``audit_row(...)`` to its own transaction instead and calls ``log_audit`` after
the commit. Never pass secrets, passwords, session ids, CSRF tokens or TOTP codes
in ``detail``.

Personal data in audit rows is kept small (decisions D5, D8):

- e-mail addresses only as their pseudonymous reference (``email_detail``,
  ``{"email_ref": …}``; ``python -m app.manage audit-ref --email …`` computes it
  for an investigation). That also covers addresses typed at the login that
  belong to no account;
- the client IP and the user agent sit in the row only (retention removes them
  after ``audit_network_days``), never in the log line; with
  ``AUDIT_TRUNCATE_IP=true`` only the network part of the IP is stored;
- the request id (``correlation_id``) is the client's ``X-Request-ID`` only if
  it looks like an id, otherwise a random one per request.
"""

from __future__ import annotations

import ipaddress
import re
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import Request

from app.config import settings
from app.db import AsyncSessionLocal
from app.logging_config import get_logger
from app.models import AuditEvent
from app.security.pseudonym import email_ref

log = get_logger("audit")

# Canonical event types.
LOGIN_SUCCESS = "login_success"
LOGIN_FAILURE = "login_failure"
LOGIN_LOCKED = "login_locked"
REAUTH_FAILURE = "reauth_failure"  # wrong password/TOTP code inside a session
LOGOUT = "logout"
PASSWORD_CHANGED = "password_changed"  # nosec B105  # audit event type, not a secret  # noqa: S105
ROLE_CHANGED = "role_changed"
USER_CREATED = "user_created"
USER_DISABLED = "user_disabled"
TOTP_ENABLED = "totp_enabled"
TOTP_DISABLED = "totp_disabled"
OIDC_LOGIN = "oidc_login"
OIDC_PROVISIONED = "oidc_provisioned"
JOB_CREATED = "job_created"
JOB_CANCELED = "job_canceled"
JOB_DELETED = "job_deleted"
ADMIN_ACTION = "admin_action"
RETENTION_POLICY_CHANGED = "retention_policy_changed"
PILOT_MODE_CHANGED = "pilot_mode_changed"
# An admin changed the links to the operator's privacy notice or imprint:
# ``changed`` holds [old, new] of each link that changed (URLs, no personal data).
LEGAL_LINKS_CHANGED = "legal_links_changed"
# Pilot mode (app/auth/approval.py): an admin let a waiting account in, or turned
# it away (= disabled it). ``target`` and ``via`` (admin, cli, oidc_admin_role).
USER_APPROVED = "user_approved"
USER_REJECTED = "user_rejected"
# Account erasure (app/privacy/erasure.py): phase 1 (requested, by whom) and
# phase 2 (done). Details carry account UUIDs and counts, never an e-mail address.
USER_DELETION_REQUESTED = "user_deletion_requested"
USER_DELETED = "user_deleted"
# A retention run that changed or deleted something, or failed somewhere
# (app/privacy/retention.py). Counts only; no actor, no request data.
RETENTION_RUN = "retention_run"
# An admin asked the maintenance service for a run now ("Jetzt ausführen").
RETENTION_RUN_REQUESTED = "retention_run_requested"
# A data export (Art. 15/20; app/privacy/export.py) was handed out: by the account
# itself or, with ``target``, by an admin. Counts only.
DATA_EXPORTED = "data_exported"
# An admin downloaded a transcript of another account's job (``owner``, ``job_id``,
# ``kind``).
FOREIGN_ARTIFACT_ACCESSED = "foreign_artifact_accessed"
# The erasure journal was replayed after a database restore
# (app/privacy/journal.py): counts of accounts and jobs deleted again.
ERASURE_REPLAYED = "erasure_replayed"


def email_detail(email: str) -> dict[str, str]:
    """The audit ``detail`` entry for an e-mail address: its reference, never the
    address itself."""
    return {"email_ref": email_ref(email)}


# X-Request-ID comes from the client (Caddy passes it on unchanged), so it is kept
# only if it looks like an id (UUID, hex, ULID, W3C traceparent, ...): no free
# text, nothing longer than the column, never cut down to a different value.
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._:-]{8,64}")


def _supplied_request_id(request: Request) -> str | None:
    """The X-Request-ID header if it was sent exactly once and is id-shaped."""
    values = request.headers.getlist("x-request-id")
    if len(values) == 1 and _REQUEST_ID_RE.fullmatch(values[0]):
        return values[0]
    return None


def correlation_id(request: Request | None) -> str | None:
    """One id per request: a valid X-Request-ID, otherwise a random UUID. Cached
    in the request state (shared by every Request object of the same request),
    so all audit events of one request carry the same id."""
    if request is None:
        return None
    corr = getattr(request.state, "audit_correlation_id", None)
    if corr is None:
        corr = _supplied_request_id(request) or str(uuid.uuid4())
        request.state.audit_correlation_id = corr
    return corr


def stored_ip(ip: str | None) -> str | None:
    """The client address as audit rows keep it: in full, or with
    ``AUDIT_TRUNCATE_IP=true`` only its network (IPv4 /24, IPv6 /48). A value
    that is no IP address is not stored when truncating."""
    if ip is None or not settings.audit_truncate_ip:
        return ip
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    prefix = 24 if addr.version == 4 else 48
    return str(ipaddress.ip_network(f"{addr}/{prefix}", strict=False).network_address)


@dataclass(frozen=True)
class AuditMeta:
    """The request side of an audit row, for code that runs outside the request."""

    source_ip: str | None = None
    user_agent: str | None = None
    correlation_id: str | None = None


def audit_meta(request: Request | None) -> AuditMeta:
    if request is None:
        return AuditMeta()
    ua = request.headers.get("user-agent")
    return AuditMeta(
        source_ip=stored_ip(request.client.host if request.client else None),
        user_agent=(ua or "")[:512] or None,
        correlation_id=correlation_id(request),
    )


def audit_row(
    *,
    event_type: str,
    actor_user_id: uuid.UUID | str | None = None,
    meta: AuditMeta | None = None,
    detail: dict[str, Any] | None = None,
) -> AuditEvent:
    """An audit row for the caller to add to its own transaction."""
    meta = meta or AuditMeta()
    actor = str(actor_user_id) if actor_user_id else None
    return AuditEvent(
        event_type=event_type,
        actor_user_id=uuid.UUID(actor) if actor else None,
        source_ip=meta.source_ip,
        user_agent=meta.user_agent,
        correlation_id=meta.correlation_id,
        detail=detail,
    )


def log_audit(
    event_type: str,
    *,
    actor_user_id: uuid.UUID | str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """The structured log line of an audit event. No IP address or user agent:
    container logs are kept outside the retention periods (size-rotated), the
    audit row holds them until ``audit_network_days``."""
    actor = str(actor_user_id) if actor_user_id else None
    log.info("audit", event_type=event_type, actor=actor, **(detail or {}))


async def record_audit(
    *,
    event_type: str,
    actor_user_id: uuid.UUID | str | None = None,
    request: Request | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    meta = audit_meta(request)
    try:
        async with AsyncSessionLocal() as db:
            db.add(
                audit_row(
                    event_type=event_type, actor_user_id=actor_user_id, meta=meta, detail=detail
                )
            )
            await db.commit()
    except Exception as exc:  # noqa: BLE001 — auditing must never break the request
        # Type only: the text of a database error may carry the row's values.
        log.warning("audit_persist_failed", event_type=event_type, error=type(exc).__name__)

    log_audit(event_type, actor_user_id=actor_user_id, detail=detail)
