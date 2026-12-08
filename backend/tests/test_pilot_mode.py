"""T88 pilot mode: new SSO accounts wait for an admin's approval.

Waiting accounts may sign in and read /auth/me (the SPA's waiting page); every
other call with a session answers 403 pending_approval. Admins approve or
reject (= disable) in the admin API or with ``manage approve``; an account being
erased is never let in again. OIDC_REQUIRED_ROLES refuses SSO sign-ins without
one of its roles before any account is created or synced.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest
import redis
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

from app import notifications
from app.auth import approval, oidc
from app.config import settings
from app.db import SyncSessionLocal
from app.manage import main as manage
from app.models import AppRole, ApprovalStatus, AuditEvent, IdentityProvider, RuntimeSettings, User

ISSUER = "https://sso.example.com/realms/skriptor"
ORIGIN = "http://testserver"
BASE_URL = "http://testserver"
PENDING = {"detail": "pending_approval"}


# ---- helpers ------------------------------------------------------------------------
def _set_pilot(on: bool) -> None:
    with SyncSessionLocal() as db:
        db.execute(update(RuntimeSettings).values(pilot_mode=on))
        db.commit()


def _row(user_id) -> User:
    with SyncSessionLocal() as db:
        return db.get(User, user_id)


def _by_subject(subject: str) -> User | None:
    with SyncSessionLocal() as db:
        return db.execute(
            select(User).where(User.external_issuer == ISSUER, User.external_subject == subject)
        ).scalar_one_or_none()


def _audit(event_type: str) -> list[tuple[uuid.UUID | None, dict | None]]:
    with SyncSessionLocal() as db:
        rows = db.execute(
            select(AuditEvent.actor_user_id, AuditEvent.detail)
            .where(AuditEvent.event_type == event_type)
            .order_by(AuditEvent.ts)
        ).all()
    return [tuple(r) for r in rows]


def _user_count() -> int:
    with SyncSessionLocal() as db:
        return len(db.execute(select(User.id)).all())


def _full_app():
    """The real app with the OIDC routes (app.main mounts them only when OIDC is on)."""
    from app.auth import oidc_routes
    from app.main import create_app

    app = create_app()
    app.include_router(oidc_routes.router, prefix="/api")
    return app


def _fake_idp(monkeypatch, *, subject: str, email: str, roles: list[str] | None = None) -> dict:
    """Stand in for Keycloak; change the returned dict to sign in as someone else."""
    identity = {"subject": subject, "email": email, "roles": list(roles or [])}

    async def _exchange(code: str, verifier: str) -> dict:
        return {"id_token": "id", "access_token": "at", "refresh_token": "rt", "expires_in": 300}  # nosec B105  # fake tokens of the stubbed IdP

    def _validate(id_token: str, expected_nonce: str) -> dict:
        return {
            "iss": ISSUER,
            "sub": identity["subject"],
            "email": identity["email"],
            "email_verified": True,
        }

    monkeypatch.setattr(oidc, "exchange_code", _exchange)
    monkeypatch.setattr(oidc, "validate_id_token", _validate)
    monkeypatch.setattr(oidc, "extract_roles", lambda _at: list(identity["roles"]))
    return identity


async def _sso_sign_in(c: AsyncClient):
    start = await c.get("/api/auth/oidc/login")
    assert start.status_code == 302
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    return await c.get("/api/auth/oidc/callback", params={"code": "c", "state": state})


@pytest.fixture
def mails(monkeypatch) -> list[tuple[list[str], int]]:
    """SMTP configured; records the admin mails instead of sending them."""
    sent: list[tuple[list[str], int]] = []

    def _record(recipients: list[str], *, pending: int) -> int:
        sent.append((sorted(recipients), pending))
        return len(recipients)

    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from", "skriptor@example.com")
    monkeypatch.setattr(notifications, "send_approval_request_emails", _record)
    return sent


# ---- pure rules -----------------------------------------------------------------------
def _account(status: ApprovalStatus, *, disabled: bool = False, erasing: bool = False) -> User:
    return User(
        email="someone@example.com",
        identity_provider=IdentityProvider.keycloak,
        app_role=AppRole.user,
        approval_status=status,
        disabled=disabled,
        deletion_requested_at=datetime.now(UTC) if erasing else None,
    )


@pytest.mark.unit
def test_only_new_non_admin_accounts_wait_and_only_in_pilot_mode():
    assert approval.initial_status(pilot_mode=True, role=AppRole.user) == ApprovalStatus.pending
    assert approval.initial_status(pilot_mode=True, role=AppRole.admin) == ApprovalStatus.approved
    assert approval.initial_status(pilot_mode=False, role=AppRole.user) == ApprovalStatus.approved


@pytest.mark.unit
def test_approval_rules():
    waiting = _account(ApprovalStatus.pending)
    assert approval.approve(waiting) is True
    assert waiting.approval_status == ApprovalStatus.approved
    assert approval.approve(waiting) is False  # idempotent

    # Approving a rejected account enables it again (rejecting disabled it) ...
    rejected = _account(ApprovalStatus.rejected, disabled=True)
    assert approval.approve(rejected) is True
    assert (rejected.approval_status, rejected.disabled) == (ApprovalStatus.approved, False)
    # ... approving a waiting one keeps a "disabled" an admin set on purpose.
    held = _account(ApprovalStatus.pending, disabled=True)
    assert approval.approve(held) is True
    assert held.disabled is True


@pytest.mark.unit
def test_rejection_rules():
    waiting = _account(ApprovalStatus.pending)
    assert approval.reject(waiting) is True
    assert (waiting.approval_status, waiting.disabled) == (ApprovalStatus.rejected, True)
    assert approval.reject(waiting) is False  # idempotent

    with pytest.raises(approval.ApprovalRefused) as exc:
        approval.reject(_account(ApprovalStatus.approved))
    assert exc.value.reason == "not_pending"


@pytest.mark.unit
@pytest.mark.parametrize("decide", [approval.approve, approval.reject])
def test_an_account_being_erased_is_never_let_in_or_changed(decide):
    for status in (ApprovalStatus.pending, ApprovalStatus.rejected):
        account = _account(status, disabled=True, erasing=True)
        with pytest.raises(approval.ApprovalRefused) as exc:
            decide(account)
        assert exc.value.reason == "deletion_pending"
        assert (account.approval_status, account.disabled) == (status, True)


@pytest.mark.unit
def test_required_roles(monkeypatch):
    monkeypatch.setattr(settings, "oidc_admin_roles", "skriptor-admin")
    monkeypatch.setattr(settings, "oidc_required_roles", "")
    assert oidc.has_required_role([]) is True  # off by default

    monkeypatch.setattr(settings, "oidc_required_roles", " skriptor-user , pilot ")
    assert settings.oidc_required_roles_list == ["skriptor-user", "pilot"]
    assert oidc.has_required_role([]) is False
    assert oidc.has_required_role(["offline_access", "uma_authorization"]) is False
    assert oidc.has_required_role(["pilot"]) is True
    assert oidc.has_required_role(["skriptor-user"]) is True
    assert oidc.has_required_role(["skriptor-admin"]) is True  # an admin role always counts


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("required", "roles", "kept"),
    [
        ("", [], True),  # off: no check at a refresh either
        ("skriptor-user", ["skriptor-user"], True),
        ("skriptor-user", ["offline_access"], False),  # the role was taken away
    ],
)
async def test_token_refresh_checks_the_required_roles(monkeypatch, required, roles, kept):
    from app.security import sessions

    monkeypatch.setattr(settings, "oidc_required_roles", required)
    monkeypatch.setattr(settings, "oidc_admin_roles", "skriptor-admin")

    async def _refresh(token):
        return {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 300}  # nosec B105  # fake tokens of the stubbed IdP

    persisted: list = []

    async def _persist(sid, data):
        persisted.append(sid)

    monkeypatch.setattr(oidc, "refresh_tokens", _refresh)
    monkeypatch.setattr(oidc, "extract_roles", lambda token: roles if token == "new-access" else [])  # nosec B105  # compares a fake token
    monkeypatch.setattr(sessions, "persist_session", _persist)
    csrf_secret = "x"  # nosec B105  # dummy session field
    # Fake tokens: the refresh is stubbed.
    access_token = "old"  # nosec B105  # fake token
    refresh_token = "old-refresh"  # nosec B105  # fake token
    tokens = sessions.OIDCTokens(
        access_token=access_token, refresh_token=refresh_token, expires_at=0.0
    )
    data = sessions.SessionData(
        user_id=str(uuid.uuid4()),
        auth_method="keycloak",
        csrf_secret=csrf_secret,
        created_at=0.0,
        last_seen=0.0,
        oidc=tokens,
    )
    assert await oidc.ensure_valid_oidc("sid-1", data) is kept
    assert persisted == (["sid-1"] if kept else [])
    assert data.oidc.access_token == ("new-access" if kept else "old")


@pytest.mark.unit
def test_admin_mail_names_nobody(monkeypatch):
    monkeypatch.setattr(settings, "smtp_from", "skriptor@example.com")
    msg = notifications.build_approval_request_message("admin@example.com", pending=3)
    body = msg.get_content()
    assert msg["Subject"] == "Neues Konto wartet auf Freigabe"
    assert msg["To"] == "admin@example.com"
    assert "3 Anfragen warten" in body
    assert f"{settings.app_public_url.rstrip('/')}/admin?approval=pending" in body
    assert "@" not in body.replace("admin@example.com", "")  # no requester's address
    one = notifications.build_approval_request_message("admin@example.com", pending=1)
    assert "Eine Anfrage wartet" in one.get_content()


@pytest.mark.unit
def test_admin_mail_is_not_sent_without_smtp(monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "")
    assert notifications.send_approval_request_emails(["admin@example.com"], pending=1) == 0


@pytest.mark.unit
def test_only_me_csrf_and_logout_skip_the_approval_check():
    """Every route that needs a session also needs an approved account, except the
    three the waiting page uses. A new route that forgets it fails here."""
    from fastapi.routing import APIRoute, iter_route_contexts

    from app.auth.deps import approved_user, current_session

    def calls(dependant) -> set:
        found = set()
        for dep in dependant.dependencies:
            found.add(dep.call)
            found |= calls(dep)
        return found

    open_to_waiting = set()
    guarded = set()
    # Included routers form a tree: iterate the effective routes (full path, the
    # dependencies of every including router).
    for route in iter_route_contexts(_full_app().routes):
        if not isinstance(route.original_route, APIRoute):
            continue
        deps = calls(route.dependant)
        if current_session not in deps:
            continue  # public: no session at all (branding, auth config, healthz, ...)
        for method in route.methods:
            (guarded if approved_user in deps else open_to_waiting).add((method, route.path))
    assert open_to_waiting == {
        ("GET", "/api/auth/me"),
        ("GET", "/api/auth/csrf"),
        ("POST", "/api/auth/logout"),
    }
    assert {("GET", "/api/jobs"), ("POST", "/api/auth/change-password")} <= guarded
    assert ("GET", "/api/admin/users") in guarded


@pytest.mark.unit
@pytest.mark.asyncio
async def test_approval_check_answers_403_pending_approval():
    from fastapi import Depends, FastAPI

    from app.auth.deps import active_user, current_user, require_admin

    account = {"user": _account(ApprovalStatus.pending)}
    mini = FastAPI()

    @mini.get("/work")
    async def work(_user: User = Depends(active_user)) -> dict:
        return {"ok": True}

    @mini.get("/admin")
    async def admin_only(_user: User = Depends(require_admin)) -> dict:
        return {"ok": True}

    mini.dependency_overrides[current_user] = lambda: account["user"]
    async with AsyncClient(transport=ASGITransport(app=mini), base_url=BASE_URL) as c:
        for path in ("/work", "/admin"):
            r = await c.get(path)
            assert (r.status_code, r.json()) == (403, PENDING), path
            assert r.headers["x-reason"] == "pending-approval"

        account["user"] = _account(ApprovalStatus.rejected)  # disabled in practice
        assert (await c.get("/work")).status_code == 403

        approved = _account(ApprovalStatus.approved)
        approved.must_change_password = False
        account["user"] = approved
        assert (await c.get("/work")).json() == {"ok": True}
        assert (await c.get("/admin")).json() == {"detail": "Keine Berechtigung"}


# ---- a waiting account ----------------------------------------------------------------
@pytest.mark.asyncio
async def test_waiting_account_sees_only_its_status(client, create_user, login, csrf_headers):
    user = create_user(approval_status=ApprovalStatus.pending)
    r = await login(client, user)
    assert r.status_code == 200, r.text
    assert r.json()["approval_status"] == "pending"

    me = await client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["approval_status"] == "pending"
    assert (await client.get("/api/auth/csrf")).status_code == 200
    # Public endpoints need no session and stay reachable.
    assert (await client.get("/api/branding")).status_code == 200
    assert (await client.get("/api/auth/config")).status_code == 200

    for method, path, body in (
        ("GET", "/api/jobs", None),
        ("GET", "/api/jobs/capabilities", None),
        ("POST", "/api/uploads", {"filename": "a.wav"}),
        ("POST", "/api/account/export", None),
        ("PATCH", "/api/account/preferences", {"notify_on_completion": False}),
        ("POST", "/api/auth/totp/setup", None),
        ("POST", "/api/auth/change-password", {"current_password": "x", "new_password": "y"}),  # nosec B105  # dummy body of a blocked request
        ("GET", "/api/admin/users", None),
    ):
        r = await client.request(method, path, json=body, headers=csrf_headers(client))
        assert r.status_code == 403, (method, path, r.text)
        assert r.json() == PENDING, (method, path)
        assert r.headers["x-reason"] == "pending-approval"

    r = await client.post("/api/auth/logout", headers=csrf_headers(client))
    assert r.status_code == 200
    assert (await client.get("/api/auth/me")).status_code == 401


# ---- SSO provisioning in pilot mode ---------------------------------------------------
@pytest.mark.asyncio
async def test_new_sso_account_waits_and_admins_get_one_mail(
    client, create_user, monkeypatch, mails
):
    _set_pilot(True)
    create_user(email="admin@example.com", role=AppRole.admin)
    create_user(email="second.admin@example.com", role=AppRole.admin)
    # No mail to: a disabled admin, an admin being erased, a placeholder address,
    # a normal account.
    create_user(email="off.admin@example.com", role=AppRole.admin, disabled=True)
    create_user(
        email="leaving.admin@example.com",
        role=AppRole.admin,
        disabled=True,
        deletion_requested_at=datetime.now(UTC),
    )
    create_user(
        email="sub-x@sso.local",
        role=AppRole.admin,
        provider=IdentityProvider.keycloak,
        password=None,
    )
    create_user(email="plain@example.com")

    identity = _fake_idp(monkeypatch, subject="sub-new", email="new.person@example.com")
    async with AsyncClient(transport=ASGITransport(app=_full_app()), base_url=BASE_URL) as c:
        r = await _sso_sign_in(c)
        assert r.status_code == 302
        assert r.headers["location"] == f"{BASE_URL}/"
        me = await c.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["approval_status"] == "pending"
        r = await c.get("/api/jobs")
        assert (r.status_code, r.json()) == (403, PENDING)

        # A second request within the interval is not announced separately.
        identity.update(subject="sub-other", email="other.person@example.com")
        c.cookies.clear()
        assert (await _sso_sign_in(c)).headers["location"] == f"{BASE_URL}/"

    new = _by_subject("sub-new")
    assert new.approval_status == ApprovalStatus.pending
    assert new.disabled is False
    assert _by_subject("sub-other").approval_status == ApprovalStatus.pending
    assert mails == [(["admin@example.com", "second.admin@example.com"], 1)]
    created = [d for actor, d in _audit("user_created") if actor == new.id]
    assert created == [
        {"target": str(new.id), "via": "oidc", "role": "user", "approval": "pending"}
    ]


@pytest.mark.asyncio
async def test_no_admin_mail_without_smtp(client, create_user, monkeypatch):
    _set_pilot(True)
    create_user(email="admin@example.com", role=AppRole.admin)
    calls: list = []
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(
        notifications, "send_approval_request_emails", lambda *a, **k: calls.append(a)
    )
    _fake_idp(monkeypatch, subject="sub-new", email="new.person@example.com")
    async with AsyncClient(transport=ASGITransport(app=_full_app()), base_url=BASE_URL) as c:
        await _sso_sign_in(c)
    assert _by_subject("sub-new").approval_status == ApprovalStatus.pending
    assert calls == []


@pytest.mark.asyncio
async def test_pilot_mode_spares_idp_admins_existing_and_later_accounts(client, monkeypatch, mails):
    identity = _fake_idp(monkeypatch, subject="sub-before", email="before@example.com")
    async with AsyncClient(transport=ASGITransport(app=_full_app()), base_url=BASE_URL) as c:
        await _sso_sign_in(c)  # pilot mode off: approved
        _set_pilot(True)
        c.cookies.clear()
        await _sso_sign_in(c)  # the same, existing account stays approved
        assert (await c.get("/api/auth/me")).json()["approval_status"] == "approved"

        # An account the IdP makes an app admin never waits.
        identity.update(subject="sub-admin", email="sso.admin@example.com")
        identity["roles"] = list(settings.oidc_admin_roles_list)
        c.cookies.clear()
        await _sso_sign_in(c)
        assert (await c.get("/api/admin/users")).status_code == 200

    assert _by_subject("sub-before").approval_status == ApprovalStatus.approved
    assert _by_subject("sub-admin").approval_status == ApprovalStatus.approved
    assert mails == []


@pytest.mark.asyncio
async def test_waiting_account_that_became_idp_admin_is_approved(client, monkeypatch):
    _set_pilot(True)
    identity = _fake_idp(monkeypatch, subject="sub-w", email="waiting@example.com")
    async with AsyncClient(transport=ASGITransport(app=_full_app()), base_url=BASE_URL) as c:
        await _sso_sign_in(c)
        user_id = _by_subject("sub-w").id
        assert _row(user_id).approval_status == ApprovalStatus.pending

        identity["roles"] = list(settings.oidc_admin_roles_list)
        c.cookies.clear()
        await _sso_sign_in(c)
        assert (await c.get("/api/admin/users")).status_code == 200

    assert _row(user_id).approval_status == ApprovalStatus.approved
    assert _audit("user_approved") == [
        (user_id, {"target": str(user_id), "via": "oidc_admin_role"})
    ]


@pytest.mark.asyncio
async def test_runtime_switch_in_admin_settings_takes_effect(
    client, create_user, login, csrf_headers, monkeypatch
):
    admin = create_user(role=AppRole.admin)
    await login(client, admin)
    r = await client.put(
        "/api/admin/settings", json={"pilot_mode": True}, headers=csrf_headers(client)
    )
    assert r.status_code == 200 and r.json()["pilot_mode"] is True

    _fake_idp(monkeypatch, subject="sub-rt", email="runtime@example.com")
    async with AsyncClient(transport=ASGITransport(app=_full_app()), base_url=BASE_URL) as c:
        await _sso_sign_in(c)
    assert _by_subject("sub-rt").approval_status == ApprovalStatus.pending

    r = await client.get("/api/admin/users/pending-count")
    assert r.json() == {"pending": 1, "pilot_mode": True}


# ---- OIDC_REQUIRED_ROLES -------------------------------------------------------------
@pytest.mark.asyncio
async def test_required_role_missing_refuses_before_any_account_exists(client, monkeypatch):
    monkeypatch.setattr(settings, "oidc_required_roles", "skriptor-user")
    identity = _fake_idp(monkeypatch, subject="sub-r", email="no.role@example.com", roles=[])
    async with AsyncClient(transport=ASGITransport(app=_full_app()), base_url=BASE_URL) as c:
        r = await _sso_sign_in(c)
        assert r.headers["location"] == f"{BASE_URL}/login?error=role"
        assert settings.effective_cookie_name not in " ".join(r.headers.get_list("set-cookie"))
        assert (await c.get("/api/auth/me")).status_code == 401
        assert _user_count() == 0
        assert _audit("login_failure") == [
            (None, {"reason": "role_missing", "auth_method": "keycloak"})
        ]
        assert _audit("oidc_login") == []

        identity["roles"] = ["skriptor-user"]
        r = await _sso_sign_in(c)
        assert r.headers["location"] == f"{BASE_URL}/"
        assert (await c.get("/api/auth/me")).status_code == 200

    sessions = redis.from_url(settings.redis_url(settings.redis_db_sessions))
    assert len(sessions.keys("sess:*")) == 1  # only the second sign-in got one


@pytest.mark.asyncio
async def test_required_role_missing_refuses_existing_account_without_sync(client, monkeypatch):
    identity = _fake_idp(monkeypatch, subject="sub-e", email="known@example.com", roles=[])
    async with AsyncClient(transport=ASGITransport(app=_full_app()), base_url=BASE_URL) as c:
        await _sso_sign_in(c)  # no required roles yet
    known = _by_subject("sub-e")

    monkeypatch.setattr(settings, "oidc_required_roles", "skriptor-user")
    identity.update(email="renamed@example.com")
    async with AsyncClient(transport=ASGITransport(app=_full_app()), base_url=BASE_URL) as c:
        r = await _sso_sign_in(c)
        assert r.headers["location"] == f"{BASE_URL}/login?error=role"
    after = _row(known.id)
    assert after.email == "known@example.com"  # nothing synced
    assert after.last_login_at == known.last_login_at
    assert (known.id, {"reason": "role_missing", "auth_method": "keycloak"}) in _audit(
        "login_failure"
    )

    # An admin role always counts.
    identity["roles"] = list(settings.oidc_admin_roles_list)
    async with AsyncClient(transport=ASGITransport(app=_full_app()), base_url=BASE_URL) as c:
        r = await _sso_sign_in(c)
        assert r.headers["location"] == f"{BASE_URL}/"


# ---- admin decisions ----------------------------------------------------------------
@pytest.mark.asyncio
async def test_admin_filters_and_counts_waiting_accounts(client, create_user, login):
    admin = create_user(role=AppRole.admin)
    a = create_user(email="a@example.com", approval_status=ApprovalStatus.pending)
    b = create_user(email="b@example.com", approval_status=ApprovalStatus.pending)
    erasing = create_user(
        email="erasing@example.com",
        approval_status=ApprovalStatus.pending,
        disabled=True,
        deletion_requested_at=datetime.now(UTC),
    )
    create_user(email="no@example.com", approval_status=ApprovalStatus.rejected, disabled=True)
    await login(client, admin)

    r = await client.get("/api/admin/users/pending-count")
    assert r.json() == {"pending": 2, "pilot_mode": False}  # not the one being erased

    r = await client.get("/api/admin/users", params={"approval": "pending"})
    assert r.status_code == 200
    assert {u["email"] for u in r.json()} == {a.email, b.email, erasing.email}
    assert {u["approval_status"] for u in r.json()} == {"pending"}
    all_users = (await client.get("/api/admin/users")).json()
    assert len(all_users) == 5
    assert (await client.get("/api/admin/users", params={"approval": "maybe"})).status_code == 422


@pytest.mark.asyncio
async def test_approve_lets_the_waiting_session_in(
    client, create_user, login, csrf_headers, monkeypatch
):
    _set_pilot(True)
    admin = create_user(role=AppRole.admin)
    await login(client, admin)
    _fake_idp(monkeypatch, subject="sub-a", email="applicant@example.com")
    async with AsyncClient(transport=ASGITransport(app=_full_app()), base_url=BASE_URL) as c:
        await _sso_sign_in(c)
        assert (await c.get("/api/jobs")).status_code == 403
        user_id = _by_subject("sub-a").id

        r = await client.post(f"/api/admin/users/{user_id}/approve", headers={"Origin": ORIGIN})
        assert r.status_code == 403  # CSRF
        r = await client.post(f"/api/admin/users/{user_id}/approve", headers=csrf_headers(client))
        assert r.status_code == 200, r.text
        assert r.json()["approval_status"] == "approved"
        assert r.json()["disabled"] is False

        # The same session, no new sign-in needed.
        assert (await c.get("/api/jobs")).status_code == 200
        assert (await c.get("/api/auth/me")).json()["approval_status"] == "approved"

        again = await client.post(
            f"/api/admin/users/{user_id}/approve", headers=csrf_headers(client)
        )
        assert again.status_code == 200
    assert _audit("user_approved") == [(admin.id, {"target": str(user_id), "via": "admin"})]


@pytest.mark.asyncio
async def test_reject_disables_and_signs_out(client, create_user, login, csrf_headers, monkeypatch):
    _set_pilot(True)
    admin = create_user(role=AppRole.admin)
    await login(client, admin)
    _fake_idp(monkeypatch, subject="sub-r", email="rejected@example.com")
    async with AsyncClient(transport=ASGITransport(app=_full_app()), base_url=BASE_URL) as c:
        await _sso_sign_in(c)
        user_id = _by_subject("sub-r").id
        r = await client.post(f"/api/admin/users/{user_id}/reject", headers=csrf_headers(client))
        assert r.status_code == 200, r.text
        assert (r.json()["approval_status"], r.json()["disabled"]) == ("rejected", True)
        assert (await c.get("/api/auth/me")).status_code == 401  # session ended

        # Signing in again opens no new request: the account is disabled.
        c.cookies.clear()
        r = await _sso_sign_in(c)
        assert r.headers["location"] == f"{BASE_URL}/login?error=disabled"

    sessions = redis.from_url(settings.redis_url(settings.redis_db_sessions))
    assert sessions.exists(f"usess:{user_id}") == 0
    assert _audit("user_rejected") == [(admin.id, {"target": str(user_id), "via": "admin"})]
    assert _row(user_id).approval_status == ApprovalStatus.rejected


@pytest.mark.asyncio
async def test_rejected_account_comes_back_only_through_approval(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    rejected = create_user(approval_status=ApprovalStatus.rejected, disabled=True)
    await login(client, admin)

    r = await client.patch(
        f"/api/admin/users/{rejected.id}", json={"disabled": False}, headers=csrf_headers(client)
    )
    assert r.status_code == 409
    assert _row(rejected.id).disabled is True

    r = await client.post(f"/api/admin/users/{rejected.id}/approve", headers=csrf_headers(client))
    assert r.status_code == 200
    row = _row(rejected.id)
    assert (row.approval_status, row.disabled) == (ApprovalStatus.approved, False)


@pytest.mark.asyncio
async def test_reject_only_waiting_accounts(client, create_user, login, csrf_headers):
    admin = create_user(role=AppRole.admin)
    member = create_user()
    await login(client, admin)
    for target in (member.id, admin.id):
        r = await client.post(f"/api/admin/users/{target}/reject", headers=csrf_headers(client))
        assert r.status_code == 409
        assert _row(target).disabled is False
    assert _audit("user_rejected") == []
    r = await client.post(f"/api/admin/users/{uuid.uuid4()}/reject", headers=csrf_headers(client))
    assert r.status_code == 404
    r = await client.post("/api/admin/users/not-a-uuid/approve", headers=csrf_headers(client))
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_account_being_erased_cannot_be_approved_or_rejected(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    leaving = create_user(
        approval_status=ApprovalStatus.pending,
        disabled=True,
        deletion_requested_at=datetime.now(UTC),
    )
    await login(client, admin)
    for action in ("approve", "reject"):
        r = await client.post(
            f"/api/admin/users/{leaving.id}/{action}", headers=csrf_headers(client)
        )
        assert r.status_code == 409, action
        assert r.json()["detail"] == "Das Konto wird gerade gelöscht"
    row = _row(leaving.id)
    assert (row.approval_status, row.disabled) == (ApprovalStatus.pending, True)
    assert _audit("user_approved") == [] and _audit("user_rejected") == []


@pytest.mark.asyncio
async def test_only_admins_decide(client, create_user, login, csrf_headers):
    member = create_user()
    waiting = create_user(approval_status=ApprovalStatus.pending)
    await login(client, member)
    for path in (
        f"/api/admin/users/{waiting.id}/approve",
        f"/api/admin/users/{waiting.id}/reject",
    ):
        assert (await client.post(path, headers=csrf_headers(client))).status_code == 403
    assert (await client.get("/api/admin/users/pending-count")).status_code == 403
    assert _row(waiting.id).approval_status == ApprovalStatus.pending


# ---- CLI ------------------------------------------------------------------------------
def test_cli_approve(create_user, capsys):
    waiting = create_user(
        provider=IdentityProvider.keycloak, password=None, approval_status=ApprovalStatus.pending
    )
    assert manage(["list-users"]) == 0
    assert "approval-pending" in capsys.readouterr().out

    assert manage(["approve", "--email", f"  {waiting.email.upper()} "]) == 0
    assert _row(waiting.id).approval_status == ApprovalStatus.approved
    assert _audit("user_approved") == [(None, {"target": waiting.id_str, "via": "cli"})]
    assert manage(["approve", "--email", waiting.email]) == 0  # nothing to do
    assert len(_audit("user_approved")) == 1

    assert manage(["approve", "--email", "nobody@example.com"]) == 1


def test_cli_approve_refuses_an_account_being_erased(create_user, capsys):
    leaving = create_user(
        approval_status=ApprovalStatus.rejected,
        disabled=True,
        deletion_requested_at=datetime.now(UTC),
    )
    assert manage(["approve", "--email", leaving.email]) == 1
    assert "being deleted" in capsys.readouterr().err
    row = _row(leaving.id)
    assert (row.approval_status, row.disabled) == (ApprovalStatus.rejected, True)
    assert _audit("user_approved") == []


def test_create_admin_approves_the_account(create_user):
    local = create_user(approval_status=ApprovalStatus.pending)
    assert manage(["create-admin", "--email", local.email, "--password", "Other-Passw0rd!x"]) == 0
    row = _row(local.id)
    assert (row.app_role, row.approval_status) == (AppRole.admin, ApprovalStatus.approved)
    assert _audit("user_approved") == [(None, {"target": local.id_str, "via": "cli"})]
