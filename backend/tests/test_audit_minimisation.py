"""T87-11 / T40 / T41: the audit log keeps e-mail addresses only as references, IP
addresses only in the row (optionally truncated), request ids only if id-shaped;
account creation and an admin's access to another account's transcript are
audited; logs carry no addresses."""

from __future__ import annotations

import io
import json
import logging
import uuid

import pytest
import structlog
from sqlalchemy import select
from starlette.requests import Request

from app import audit
from app.audit import correlation_id, email_detail, stored_ip
from app.config import settings
from app.db import SyncSessionLocal
from app.manage import main as manage
from app.models import AppRole, AuditEvent, JobStatus, User
from app.security.pseudonym import email_ref

ORIGIN = "http://testserver"


def _events(event_type: str | None = None) -> list[AuditEvent]:
    with SyncSessionLocal() as db:
        stmt = select(AuditEvent).order_by(AuditEvent.ts)
        if event_type:
            stmt = stmt.where(AuditEvent.event_type == event_type)
        return list(db.execute(stmt).scalars())


def _is_uuid(value: str | None) -> bool:
    try:
        return value is not None and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _scope(*request_ids: str, client=("203.0.113.77", 4711)) -> dict:
    headers = [(b"x-request-id", v.encode("latin-1")) for v in request_ids]
    return {"type": "http", "headers": headers, "client": client}


# ---- e-mail references ---------------------------------------------------------------
@pytest.mark.unit
def test_email_detail_is_the_reference_only():
    assert email_detail(" Alice@Example.COM ") == {"email_ref": email_ref("alice@example.com")}
    assert len(email_ref("a@example.com")) == 32


@pytest.mark.asyncio
async def test_failed_logins_store_no_address(client, create_user):
    user = create_user()
    attempts = [
        ("nobody-here@example.com", "x-password-123"),  # no account
        (user.email, "wrong-password-123"),  # wrong password
    ]
    for email, password in attempts:
        r = await client.post(
            "/api/auth/login",
            json={"email": email, "password": password},
            headers={"Origin": ORIGIN},
        )
        assert r.status_code == 401
    rows = _events("login_failure")
    assert [r.detail for r in rows] == [
        {"email_ref": email_ref("nobody-here@example.com"), "reason": "no_local_user"},
        {"email_ref": email_ref(user.email), "reason": "bad_password"},
    ]
    assert "@" not in json.dumps([r.detail for r in _events()])


@pytest.mark.asyncio
async def test_locked_login_stores_no_address(client, create_user, monkeypatch):
    monkeypatch.setattr(settings, "account_lockout_threshold", 1)
    user = create_user()
    for _ in range(2):
        await client.post(
            "/api/auth/login",
            json={"email": user.email, "password": "wrong-password-123"},  # nosec B105  # wrong password (negative test)
            headers={"Origin": ORIGIN},
        )
    (locked,) = _events("login_locked")
    assert locked.detail == {"email_ref": email_ref(user.email)}


def test_audit_ref_cli_finds_the_rows(create_user, capsys):
    with SyncSessionLocal() as db:
        db.add(AuditEvent(event_type="login_failure", detail=email_detail("who@example.com")))
        db.add(AuditEvent(event_type="login_failure", detail=email_detail("other@example.com")))
        db.commit()
    assert manage(["audit-ref", "--email", "WHO@example.com", "--list"]) == 0
    out = capsys.readouterr().out
    assert f"email_ref: {email_ref('who@example.com')}" in out
    assert "Audit rows with this reference: 1" in out
    assert "login_failure" in out


# ---- request id (X-Request-ID) ------------------------------------------------------------
@pytest.mark.unit
@pytest.mark.parametrize(
    "rid",
    [
        "550e8400-e29b-41d4-a716-446655440000",  # UUID
        "4bf92f3577b34da6a3ce929d0e0e4736",  # 32 hex (nginx $request_id)
        "01ARZ3NDEKTSV4RRFFQ69G5FAV",  # ULID
        "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",  # W3C traceparent
        "req.2026:12_03-x",  # every allowed punctuation character
        "a" * 8,
        "a" * 64,
    ],
)
def test_id_shaped_request_id_is_kept(rid):
    assert correlation_id(Request(_scope(rid))) == rid


@pytest.mark.unit
@pytest.mark.parametrize(
    "rid",
    [
        "",
        "a" * 7,
        "a" * 65,  # longer than the column: no longer cut to 64 characters
        "has spaces in it",
        "<script>alert(1)</script>",
        "user@example.com",  # free text, personal data
        "a/b+c=d/e+f==",  # base64 alphabet beyond the id characters
        "valid-id\x7f",  # control character
        "ünïcödé-request",
    ],
)
def test_other_request_ids_are_replaced(rid):
    corr = correlation_id(Request(_scope(rid)))
    assert corr != rid and _is_uuid(corr)


@pytest.mark.unit
def test_repeated_or_missing_request_id_gets_a_fresh_one():
    assert _is_uuid(correlation_id(Request(_scope("aaaaaaaa-1", "bbbbbbbb-2"))))
    a, b = correlation_id(Request(_scope())), correlation_id(Request(_scope()))
    assert _is_uuid(a) and _is_uuid(b) and a != b
    assert correlation_id(None) is None


@pytest.mark.unit
@pytest.mark.parametrize("request_ids", [(), ("a" * 65,), ("550e8400-e29b-41d4",)])
def test_one_id_for_every_request_object_of_a_request(request_ids):
    # Middleware, dependencies and the endpoint each get their own Request object
    # on the same scope; all audit events of the request must share one id.
    scope = _scope(*request_ids)
    first = correlation_id(Request(scope))
    assert correlation_id(Request(scope)) == first
    assert correlation_id(Request(scope)) == first


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rid", "kept"),
    [
        ("550e8400-e29b-41d4-a716-446655440000", True),
        ("x" * 65, False),  # used to be stored cut to 64 characters
        ("<b>not an id</b>", False),
    ],
)
async def test_stored_correlation_id(client, create_user, login, rid, kept):
    user = create_user()
    r = await client.post(
        "/api/auth/login",
        json={"email": user.email, "password": user.password},
        headers={"Origin": ORIGIN, "X-Request-ID": rid},
    )
    assert r.status_code == 200
    (event,) = _events("login_success")
    assert (event.correlation_id == rid) is kept
    assert event.correlation_id != rid[:64] or kept
    assert _is_uuid(event.correlation_id) or kept


@pytest.mark.asyncio
async def test_events_of_one_request_share_the_correlation_id(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    target = create_user()
    assert (await login(client, admin)).status_code == 200
    r = await client.patch(
        f"/api/admin/users/{target.id}",
        json={"role": "admin", "disabled": True},
        headers=csrf_headers(client),
    )
    assert r.status_code == 200, r.text
    (role_changed,) = _events("role_changed")
    (disabled,) = _events("user_disabled")
    (login_success,) = _events("login_success")
    assert _is_uuid(role_changed.correlation_id)
    assert role_changed.correlation_id == disabled.correlation_id
    assert login_success.correlation_id != role_changed.correlation_id


# ---- IP addresses ---------------------------------------------------------------------
@pytest.mark.unit
@pytest.mark.parametrize(
    ("ip", "truncated"),
    [
        ("203.0.113.77", "203.0.113.0"),
        ("2001:db8:1234:5678::1", "2001:db8:1234::"),
        ("::ffff:198.51.100.9", "198.51.100.0"),
        ("testclient", None),  # not an address: not stored when truncating
        (None, None),
    ],
)
def test_ip_is_truncated_only_when_configured(monkeypatch, ip, truncated):
    assert stored_ip(ip) == ip  # default: the full address (removed after the IP period)
    monkeypatch.setattr(settings, "audit_truncate_ip", True)
    assert stored_ip(ip) == truncated


@pytest.mark.unit
def test_audit_meta_uses_the_truncation(monkeypatch):
    monkeypatch.setattr(settings, "audit_truncate_ip", True)
    meta = audit.audit_meta(Request(_scope("550e8400-e29b-41d4-a716-446655440000")))
    assert meta.source_ip == "203.0.113.0"
    assert meta.correlation_id == "550e8400-e29b-41d4-a716-446655440000"


@pytest.mark.asyncio
async def test_truncated_ip_in_the_stored_row(client, create_user, monkeypatch):
    monkeypatch.setattr(settings, "audit_truncate_ip", True)
    user = create_user()
    r = await client.post(
        "/api/auth/login",
        json={"email": user.email, "password": user.password},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 200
    (event,) = _events("login_success")
    assert event.source_ip == "127.0.0.0"  # httpx ASGITransport's client 127.0.0.1


# ---- the log line ----------------------------------------------------------------------
@pytest.fixture
def captured_log(monkeypatch):
    """Render structlog events as JSON lines into a buffer."""
    buf = io.StringIO()
    structlog.configure(
        processors=[structlog.processors.JSONRenderer()],
        logger_factory=structlog.PrintLoggerFactory(file=buf),
        cache_logger_on_first_use=False,
    )
    yield buf
    structlog.reset_defaults()


@pytest.mark.unit
def test_audit_log_line_has_no_ip_and_no_address(captured_log):
    audit.log_audit(
        "login_failure", actor_user_id=None, detail={**email_detail("x@example.com"), "reason": "x"}
    )
    line = json.loads(captured_log.getvalue())
    assert line["event"] == "audit"
    assert "ip" not in line
    assert line["email_ref"] == email_ref("x@example.com")
    assert "@" not in captured_log.getvalue()


@pytest.mark.unit
def test_audit_persist_failure_logs_the_type_only(captured_log, monkeypatch):
    import asyncio

    class _Boom:
        async def __aenter__(self):
            raise RuntimeError("INSERT ... ('203.0.113.77', 'Mozilla/5.0 secret')")

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(audit, "AsyncSessionLocal", lambda: _Boom())
    asyncio.run(audit.record_audit(event_type="logout"))
    out = captured_log.getvalue()
    assert "RuntimeError" in out and "203.0.113.77" not in out


# ---- accountability events --------------------------------------------------------------
@pytest.mark.asyncio
async def test_admin_download_of_a_foreign_transcript_is_audited(
    client, create_user, create_job, login, fake_minio
):
    admin = create_user(role=AppRole.admin)
    owner = create_user()
    key = f"transcripts/{owner.id}/x/out.txt"
    job = create_job(owner, status=JobStatus.succeeded, artifacts=[("txt", key, 3)])
    fake_minio.set_object(settings.minio_bucket_transcripts, key, b"abc")
    own_key = f"transcripts/{admin.id}/y/out.txt"
    own = create_job(admin, status=JobStatus.succeeded, artifacts=[("txt", own_key, 3)])
    fake_minio.set_object(settings.minio_bucket_transcripts, own_key, b"abc")
    await login(client, admin)

    assert (await client.get(f"/api/jobs/{job.id_str}/download/txt")).status_code == 200
    assert (await client.get(f"/api/jobs/{own.id_str}/download/txt")).status_code == 200
    (event,) = _events("foreign_artifact_accessed")
    assert event.actor_user_id == admin.id
    assert event.detail == {"job_id": job.id_str, "owner": owner.id_str, "kind": "txt"}


@pytest.mark.asyncio
async def test_proxy_mode_audits_the_stream_not_the_link(
    client, create_user, create_job, login, fake_minio, monkeypatch
):
    monkeypatch.setattr(settings, "storage_proxy_mode", True)
    admin = create_user(role=AppRole.admin)
    owner = create_user()
    key = f"transcripts/{owner.id}/x/out.txt"
    job = create_job(owner, status=JobStatus.succeeded, artifacts=[("txt", key, 3)])
    fake_minio.set_object(settings.minio_bucket_transcripts, key, b"abc")
    await login(client, admin)

    link = await client.get(f"/api/jobs/{job.id_str}/download/txt")
    assert link.status_code == 200
    assert _events("foreign_artifact_accessed") == []
    assert (await client.get(f"/api/jobs/{job.id_str}/artifact/txt")).status_code == 200
    assert len(_events("foreign_artifact_accessed")) == 1


def test_cli_admin_creation_is_audited():
    assert manage(["create-admin", "--email", "boss@example.com", "--password", "x" * 16]) == 0
    with SyncSessionLocal() as db:
        user = db.execute(select(User).where(User.email == "boss@example.com")).scalar_one()
    (event,) = _events("user_created")
    assert event.actor_user_id is None
    assert event.detail == {"target": str(user.id), "via": "cli", "role": "admin"}


def test_cli_promotion_is_audited(create_user):
    user = create_user(disabled=True)
    assert manage(["create-admin", "--email", user.email, "--password", "y" * 16]) == 0
    events = {e.event_type: e.detail for e in _events()}
    assert events == {
        "role_changed": {"target": user.id_str, "role": "admin", "via": "cli"},
        "user_disabled": {"target": user.id_str, "disabled": False, "via": "cli"},
        "password_changed": {"target": user.id_str, "via": "cli"},
    }


@pytest.mark.asyncio
async def test_bootstrap_admin_is_audited(client, monkeypatch, captured_log):
    from app.auth.bootstrap import bootstrap_admin

    monkeypatch.setattr(settings, "bootstrap_admin_email", "first@example.com")
    monkeypatch.setattr(settings, "bootstrap_admin_password", "Bootstrap-Passw0rd!")
    await bootstrap_admin()
    (event,) = _events("user_created")
    assert event.detail["via"] == "bootstrap" and event.detail["role"] == "admin"
    assert "first@example.com" not in captured_log.getvalue()


# ---- logs in general ----------------------------------------------------------------
@pytest.mark.unit
def test_access_log_of_uvicorn_is_off():
    from app.logging_config import mute_access_log

    logger = logging.getLogger("uvicorn.access")
    logger.addHandler(logging.StreamHandler(io.StringIO()))
    mute_access_log()
    assert logger.disabled and not logger.handlers and not logger.propagate


@pytest.mark.unit
def test_api_image_starts_uvicorn_without_access_log():
    import pathlib

    dockerfile = (pathlib.Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    cmd = next(line for line in dockerfile.splitlines() if line.startswith('CMD ["uvicorn"'))
    rest = dockerfile[dockerfile.index(cmd) :].split("\n\n")[0]
    assert '"--no-access-log"' in rest


@pytest.mark.unit
@pytest.mark.asyncio
async def test_request_line_has_the_route_template_and_nothing_personal(captured_log):
    from fastapi import APIRouter, FastAPI

    from app.request_log import RequestLogMiddleware

    app = FastAPI()
    # Included under a prefix like the app's routers: the line has the full template.
    account = APIRouter(prefix="/account")

    @account.get("/export/{token}")
    async def _export(token: str):
        return {"ok": True}

    app.include_router(account, prefix="/api")

    @app.get("/api/healthz")
    async def _health():
        return {"ok": True}

    app.add_middleware(RequestLogMiddleware)
    from httpx import ASGITransport, AsyncClient

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        await c.get("/api/account/export/secret-token-123?email=x@example.com")
        await c.get("/api/healthz")
        await c.get("/api/nowhere/123")
    lines = [json.loads(line) for line in captured_log.getvalue().splitlines()]
    assert [(line["route"], line["status"]) for line in lines] == [
        ("/api/account/export/{token}", 200),
        ("<unmatched>", 404),
    ]
    text = captured_log.getvalue()
    for secret in ("secret-token-123", "x@example.com", "127.0.0.1", "nowhere"):
        assert secret not in text
