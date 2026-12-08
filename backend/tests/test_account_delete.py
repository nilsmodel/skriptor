"""Self-service account deletion (DELETE /api/account, decision D9): e-mail typed
as confirmation, re-authentication (password plus TOTP code for local accounts,
a recent sign-in at the IdP for SSO accounts, ``prompt=login``/``max_age=0`` on
the re-authentication round trip), the last-admin guard, CSRF, and the shared
two-phase erasure behind it."""

from __future__ import annotations

import json
import secrets
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pyotp
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.audit import REAUTH_FAILURE, USER_DELETED, USER_DELETION_REQUESTED
from app.auth import oidc
from app.auth.reauth import SSO_REAUTH_MAX_AGE
from app.config import settings
from app.db import SyncSessionLocal
from app.models import AppRole, AuditEvent, IdentityProvider, Job, JobStatus, User
from app.redis_client import sync_ratelimit_redis, sync_session_redis
from app.security import csrf, totp
from app.security.ratelimit import lockout_key
from app.security.sessions import SessionData

UPLOADS = settings.minio_bucket_uploads
TRANSCRIPTS = settings.minio_bucket_transcripts
ORIGIN = "http://testserver"
BASE_URL = "http://testserver"
SID_COOKIE = settings.effective_cookie_name
CSRF_COOKIE = settings.effective_csrf_cookie_name
ISSUER = "https://sso.example.com/realms/skriptor"


# ---- helpers ------------------------------------------------------------------------
def _user(user_id) -> User | None:
    with SyncSessionLocal() as db:
        return db.get(User, user_id)


def _audit(event_type: str) -> list[AuditEvent]:
    with SyncSessionLocal() as db:
        stmt = select(AuditEvent).where(AuditEvent.event_type == event_type)
        return list(db.execute(stmt.order_by(AuditEvent.ts)).scalars())


def _seed_objects(fake_minio, user_id) -> None:
    fake_minio.put_object(UPLOADS, f"uploads/{user_id}/{uuid.uuid4()}/source.wav")
    fake_minio.put_object(TRANSCRIPTS, f"transcripts/{user_id}/{uuid.uuid4()}/result.txt")


async def _delete(client, csrf_headers, body: dict, *, with_csrf: bool = True):
    headers = csrf_headers(client) if with_csrf else {"Origin": ORIGIN}
    return await client.request("DELETE", "/api/account", json=body, headers=headers)


def _cookies_cleared(resp) -> bool:
    set_cookie = " ".join(resp.headers.get_list("set-cookie"))
    return f'{SID_COOKIE}=""' in set_cookie and f'{CSRF_COOKIE}=""' in set_cookie


def _sso_user(*, role: AppRole = AppRole.user, email: str = "sso.person@example.com"):
    with SyncSessionLocal() as db:
        u = User(
            email=email,
            email_verified=True,
            identity_provider=IdentityProvider.keycloak,
            external_issuer=ISSUER,
            external_subject=f"sub-{uuid.uuid4().hex[:8]}",
            app_role=role,
        )
        db.add(u)
        db.commit()
        return SimpleNamespace(id=u.id, id_str=str(u.id), email=email)


def _sso_session(client, user, *, auth_time: float | None) -> None:
    """Plant an SSO session as the OIDC callback creates it (tokens still valid, so
    no refresh at the IdP) and give the client its cookies."""
    sid = secrets.token_urlsafe(32)
    now = time.time()
    data = SessionData(
        user_id=user.id_str,
        auth_method="keycloak",
        csrf_secret=secrets.token_urlsafe(24),
        created_at=now,
        last_seen=now,
        amr=["oidc"],
        oidc={"access_token": "at", "id_token": "the-id-token", "expires_at": now + 3600},  # nosec B105  # fake tokens of a seeded session
        auth_time=auth_time,
        csrf_key_version=csrf.CSRF_KEY_VERSION,
    )
    r = sync_session_redis()
    r.set(f"sess:{sid}", data.model_dump_json(), ex=3600)
    r.sadd(f"usess:{user.id_str}", sid)
    client.cookies.set(SID_COOKIE, sid)
    client.cookies.set(CSRF_COOKIE, csrf.make_token(sid, data.csrf_secret))


pytestmark = pytest.mark.asyncio


# ---- local accounts -----------------------------------------------------------------
async def test_local_account_deletes_itself_with_everything(
    client, create_user, create_job, login, csrf_headers, fake_minio
):
    user = create_user()
    other = create_user()
    job = create_job(user, status=JobStatus.succeeded)
    _seed_objects(fake_minio, user.id)
    _seed_objects(fake_minio, other.id)
    assert (await login(client, user)).status_code == 200

    r = await _delete(
        client, csrf_headers, {"email": user.email.upper(), "password": user.password}
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "deleted", "reason": None, "logout_url": None}
    assert _cookies_cleared(r)

    assert _user(user.id) is None
    with SyncSessionLocal() as db:
        assert db.get(Job, job.id) is None
    assert fake_minio.keys(UPLOADS, f"uploads/{user.id}/") == []
    assert fake_minio.keys(TRANSCRIPTS, f"transcripts/{user.id}/") == []
    assert len(fake_minio.keys(UPLOADS, f"uploads/{other.id}/")) == 1
    assert _user(other.id) is not None
    assert sync_session_redis().exists(f"usess:{user.id}") == 0

    (requested,) = _audit(USER_DELETION_REQUESTED)
    assert requested.detail["by"] == "self"
    assert requested.actor_user_id == user.id
    # Pseudonymised with the rest of the account's rows (D5).
    assert requested.source_ip is None
    (deleted,) = _audit(USER_DELETED)
    assert deleted.detail["by"] == "self"
    assert user.email not in json.dumps(deleted.detail)

    client.cookies.clear()
    assert (await client.get("/api/auth/me")).status_code == 401
    again = await login(client, user)
    assert again.status_code == 401


async def test_wrong_email_or_missing_password_changes_nothing(
    client, create_user, login, csrf_headers
):
    user = create_user()
    assert (await login(client, user)).status_code == 200

    wrong = await _delete(
        client, csrf_headers, {"email": "someone.else@example.com", "password": user.password}
    )
    assert wrong.status_code == 400
    assert "E-Mail-Adresse" in wrong.json()["detail"]
    no_pw = await _delete(client, csrf_headers, {"email": user.email})
    assert no_pw.status_code == 400
    assert _user(user.id).deletion_requested_at is None
    assert _audit(REAUTH_FAILURE) == []  # neither counts as a guess
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_wrong_password_is_a_counted_reauth_failure(client, create_user, login, csrf_headers):
    user = create_user()
    assert (await login(client, user)).status_code == 200

    r = await _delete(client, csrf_headers, {"email": user.email, "password": "not-my-password-1"})  # nosec B105  # wrong password (negative test)
    assert r.status_code == 400
    assert r.json()["detail"] == "Passwort ist falsch"
    assert _user(user.id).deletion_requested_at is None
    (failure,) = _audit(REAUTH_FAILURE)
    assert failure.detail["action"] == "account_delete"
    assert failure.detail["reason"] == "bad_password"
    assert sync_ratelimit_redis().get(lockout_key(user.email)) == "1"


async def test_locked_account_cannot_try_passwords(client, create_user, login, csrf_headers):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    sync_ratelimit_redis().set(lockout_key(user.email), settings.account_lockout_threshold)
    r = await _delete(client, csrf_headers, {"email": user.email, "password": user.password})
    assert r.status_code == 429
    assert _user(user.id).deletion_requested_at is None


async def test_csrf_is_required(client, create_user, login, csrf_headers):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    r = await _delete(
        client, csrf_headers, {"email": user.email, "password": user.password}, with_csrf=False
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "CSRF-Prüfung fehlgeschlagen"
    assert _user(user.id).deletion_requested_at is None


async def test_anonymous_request_is_refused(client):
    r = await client.request(
        "DELETE", "/api/account", json={"email": "x@example.com"}, headers={"Origin": ORIGIN}
    )
    assert r.status_code == 401


async def test_two_factor_account_needs_the_code_too(
    client, create_user, login, csrf_headers, monkeypatch
):
    secret = "JBSWY3DPEHPK3PXP"  # nosec B105  # published example TOTP secret
    now = 1_700_000_010
    clock = SimpleNamespace(now=now)
    monkeypatch.setattr(totp, "time", SimpleNamespace(time=lambda: clock.now))
    gen = pyotp.TOTP(secret)
    user = create_user(totp_enabled=True, totp_secret_enc=totp.encrypt_secret(secret))
    assert (await login(client, user, totp_code=gen.at(now))).status_code == 200

    body = {"email": user.email, "password": user.password}
    no_code = await _delete(client, csrf_headers, body)
    assert no_code.status_code == 400
    assert no_code.headers.get("X-Reason") == "totp-required"
    replay = await _delete(client, csrf_headers, {**body, "totp_code": gen.at(now)})
    assert replay.status_code == 400  # spent at login: single-use
    assert _user(user.id).deletion_requested_at is None
    reasons = [row.detail["reason"] for row in _audit(REAUTH_FAILURE)]
    assert reasons == ["totp", "totp"]

    clock.now = now + 30
    ok = await _delete(client, csrf_headers, {**body, "totp_code": gen.at(now + 30)})
    assert ok.status_code == 200, ok.text
    assert _user(user.id) is None


async def test_running_job_leaves_the_erasure_pending(
    client, create_user, create_job, login, csrf_headers, fake_minio, fake_celery
):
    user = create_user()
    running = create_job(user, status=JobStatus.running)
    with SyncSessionLocal() as db:
        db.get(Job, running.id).started_at = datetime.now(UTC) - timedelta(minutes=3)
        db.commit()
    _seed_objects(fake_minio, user.id)
    assert (await login(client, user)).status_code == 200

    r = await _delete(client, csrf_headers, {"email": user.email, "password": user.password})
    assert r.status_code == 202, r.text
    assert r.json() == {"status": "pending", "reason": "active_jobs", "logout_url": None}
    assert _cookies_cleared(r)

    row = _user(user.id)
    assert row.disabled is True
    assert row.deletion_requested_by == "self"
    assert len(fake_minio.keys(TRANSCRIPTS, f"transcripts/{user.id}/")) == 1
    # The session is gone server-side, and the account cannot sign in again.
    assert sync_session_redis().exists(f"usess:{user.id}") == 0
    assert (await client.get("/api/auth/me")).status_code == 401
    assert (await login(client, user)).status_code == 401


# ---- admins ---------------------------------------------------------------------------
async def test_last_admin_cannot_delete_itself(client, create_user, login, csrf_headers):
    admin = create_user(role=AppRole.admin)
    create_user(role=AppRole.admin, disabled=True)  # does not count
    assert (await login(client, admin)).status_code == 200

    r = await _delete(client, csrf_headers, {"email": admin.email, "password": "wrong-anyway-1"})  # nosec B105  # wrong password (negative test)
    assert r.status_code == 409
    assert "letzte aktive Admin" in r.json()["detail"]
    assert _audit(REAUTH_FAILURE) == []  # refused before any password check
    assert _user(admin.id).deletion_requested_at is None


async def test_admin_can_delete_itself_while_another_admin_remains(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    other = create_user(role=AppRole.admin)
    assert (await login(client, admin)).status_code == 200
    r = await _delete(client, csrf_headers, {"email": admin.email, "password": admin.password})
    assert r.status_code == 200, r.text
    assert _user(admin.id) is None
    assert _user(other.id) is not None


# ---- SSO accounts ---------------------------------------------------------------------
async def test_sso_account_with_a_recent_sign_in_deletes_itself(
    client, csrf_headers, fake_minio, monkeypatch
):
    monkeypatch.setattr(settings, "oidc_enabled", True)
    monkeypatch.setattr(settings, "oidc_issuer", ISSUER)
    user = _sso_user()
    _seed_objects(fake_minio, user.id)
    _sso_session(client, user, auth_time=time.time() - 60)

    me = await client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["reauth_until"] is not None

    r = await _delete(client, csrf_headers, {"email": user.email})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "deleted"
    logout = urlsplit(body["logout_url"])
    assert logout.path.endswith("/protocol/openid-connect/logout")
    assert parse_qs(logout.query)["id_token_hint"] == ["the-id-token"]
    assert _cookies_cleared(r)
    assert _user(user.id) is None
    assert fake_minio.keys(UPLOADS, f"uploads/{user.id}/") == []


@pytest.mark.parametrize("auth_time", [None, "stale"])
async def test_sso_account_without_a_recent_sign_in_must_reauthenticate(
    client, csrf_headers, monkeypatch, auth_time
):
    monkeypatch.setattr(settings, "oidc_enabled", True)
    user = _sso_user()
    stamp = None if auth_time is None else time.time() - SSO_REAUTH_MAX_AGE - 5
    _sso_session(client, user, auth_time=stamp)

    r = await _delete(client, csrf_headers, {"email": user.email})
    assert r.status_code == 403
    assert r.headers.get("X-Reason") == "reauth-required"
    assert _user(user.id).deletion_requested_at is None
    assert (await client.get("/api/auth/me")).status_code == 200  # still signed in


async def test_sso_account_while_sso_is_switched_off(client, csrf_headers, monkeypatch):
    monkeypatch.setattr(settings, "oidc_enabled", False)
    user = _sso_user()
    _sso_session(client, user, auth_time=time.time())
    r = await _delete(client, csrf_headers, {"email": user.email})
    assert r.status_code == 403
    assert r.headers.get("X-Reason") == "reauth-unavailable"
    assert _user(user.id).deletion_requested_at is None


def _fake_idp(monkeypatch, subject: str, *, auth_time) -> None:
    async def _exchange(code: str, verifier: str) -> dict:
        return {"id_token": "id", "access_token": "at", "refresh_token": "rt", "expires_in": 300}  # nosec B105  # fake tokens of the stubbed IdP

    def _validate(id_token: str, expected_nonce: str) -> dict:
        claims = {
            "iss": ISSUER,
            "sub": subject,
            "email": "sso.person@example.com",
            "email_verified": True,
        }
        if auth_time is not None:
            claims["auth_time"] = auth_time
        return claims

    monkeypatch.setattr(oidc, "exchange_code", _exchange)
    monkeypatch.setattr(oidc, "validate_id_token", _validate)
    monkeypatch.setattr(oidc, "extract_roles", lambda _at: [])


def _sso_app():
    from fastapi import FastAPI

    from app.auth import oidc_routes
    from app.auth.routes import router as auth_router
    from app.privacy.account_routes import router as account_router

    mini = FastAPI()
    mini.include_router(auth_router, prefix="/api")
    mini.include_router(oidc_routes.router, prefix="/api")
    mini.include_router(account_router, prefix="/api")
    return mini


# `client` is requested only for its teardown (disposes this loop's async engine).
async def test_reauth_round_trip_forces_a_new_idp_login(client, monkeypatch):
    monkeypatch.setattr(settings, "oidc_enabled", True)
    monkeypatch.setattr(settings, "oidc_issuer", ISSUER)
    subject = "sub-reauth"
    _fake_idp(monkeypatch, subject, auth_time=int(time.time()))
    async with AsyncClient(transport=ASGITransport(app=_sso_app()), base_url=BASE_URL) as c:
        start = await c.get(
            "/api/auth/oidc/login", params={"reauth": "1", "return_to": "/account?delete=1"}
        )
        assert start.status_code == 302
        query = parse_qs(urlsplit(start.headers["location"]).query)
        assert query["prompt"] == ["login"]
        assert query["max_age"] == ["0"]
        state = query["state"][0]
        stored = json.loads(sync_session_redis().get(f"oidc:state:{state}"))
        assert stored["reauth"] is True

        back = await c.get("/api/auth/oidc/callback", params={"code": "c", "state": state})
        assert back.status_code == 302
        assert back.headers["location"] == f"{BASE_URL}/account?delete=1"
        me = (await c.get("/api/auth/me")).json()
        until = datetime.fromisoformat(me["reauth_until"])
        assert until > datetime.now(UTC) + timedelta(minutes=14)

        r = await c.request(
            "DELETE",
            "/api/account",
            json={"email": "sso.person@example.com"},
            headers={"Origin": ORIGIN, "X-CSRF-Token": c.cookies.get(CSRF_COOKIE)},
        )
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "deleted"
    with SyncSessionLocal() as db:
        assert db.execute(select(User)).scalars().all() == []


async def test_a_normal_sso_login_does_not_ask_for_reauthentication(client, monkeypatch):
    monkeypatch.setattr(settings, "oidc_enabled", True)
    async with AsyncClient(transport=ASGITransport(app=_sso_app()), base_url=BASE_URL) as c:
        start = await c.get("/api/auth/oidc/login")
    query = parse_qs(urlsplit(start.headers["location"]).query)
    assert "prompt" not in query and "max_age" not in query


async def test_idp_ignoring_the_reauth_request_does_not_count(client, monkeypatch):
    """A silent redirect on a live IdP session keeps the old auth_time."""
    monkeypatch.setattr(settings, "oidc_enabled", True)
    monkeypatch.setattr(settings, "oidc_issuer", ISSUER)
    _fake_idp(monkeypatch, "sub-silent", auth_time=int(time.time()) - 3600)
    async with AsyncClient(transport=ASGITransport(app=_sso_app()), base_url=BASE_URL) as c:
        start = await c.get("/api/auth/oidc/login", params={"reauth": "1"})
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        back = await c.get("/api/auth/oidc/callback", params={"code": "c", "state": state})
        assert back.status_code == 302
        me = (await c.get("/api/auth/me")).json()
        assert datetime.fromisoformat(me["reauth_until"]) < datetime.now(UTC)
        r = await c.request(
            "DELETE",
            "/api/account",
            json={"email": "sso.person@example.com"},
            headers={"Origin": ORIGIN, "X-CSRF-Token": c.cookies.get(CSRF_COOKIE)},
        )
        assert r.status_code == 403
        assert r.headers.get("X-Reason") == "reauth-required"
