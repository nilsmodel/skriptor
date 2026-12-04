"""Auth guard rejections (app.auth.deps) raise a fresh HTTPException each time.

Re-raising one shared, module-level exception instance prepends every request's
frames to that instance's __traceback__, so the frames (request scope, session id,
session data with the CSRF secret) stay alive for the life of the process.
"""

from __future__ import annotations

import gc
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.auth import deps
from app.models import AppRole, ApprovalStatus

ORIGIN = "http://testserver"
SID_COOKIE = "__Host-sid"


def _pinned(probe: str) -> list[str]:
    """Frames a live HTTPException's traceback still holds that are app.auth.deps
    guards or have ``probe`` (a session id, a marked object) in their locals."""
    gc.collect()
    held = []
    for exc in [o for o in gc.get_objects() if isinstance(o, StarletteHTTPException)]:
        tb = exc.__traceback__
        while tb is not None:
            frame = tb.tb_frame
            if frame.f_globals is vars(deps) or any(
                probe in repr(v) for v in frame.f_locals.values()
            ):
                held.append(frame.f_code.co_qualname)
            tb = tb.tb_next
    return held


def _tb_depth(exc: BaseException) -> int:
    depth, tb = 0, exc.__traceback__
    while tb is not None:
        depth, tb = depth + 1, tb.tb_next
    return depth


def _session(probe: str) -> tuple[str, SimpleNamespace]:
    data = SimpleNamespace(user_id=probe, csrf_secret=probe, csrf_key_version=1)
    return probe, data


# ---- Each guard on its own -------------------------------------------------
_MUST_CHANGE_HEADERS = {"X-Reason": "password-change-required"}
_REJECTIONS = [
    pytest.param(
        lambda p: deps.current_session(SimpleNamespace(probe=p)),
        (401, "Nicht angemeldet", None),
        id="no-session",
    ),
    pytest.param(
        lambda p: deps.current_user(_session(p), None),
        (401, "Nicht angemeldet", None),
        id="unknown-user",
    ),
    pytest.param(
        lambda p: deps.approved_user(
            SimpleNamespace(approval_status=ApprovalStatus.pending, probe=p)
        ),
        (403, "pending_approval", {"X-Reason": "pending-approval"}),
        id="pending-approval",
    ),
    pytest.param(
        lambda p: deps.active_user(SimpleNamespace(must_change_password=True, probe=p)),
        (403, "Passwortänderung erforderlich", _MUST_CHANGE_HEADERS),
        id="password-change-required",
    ),
    pytest.param(
        lambda p: deps.require_admin(SimpleNamespace(app_role=AppRole.user, probe=p)),
        (403, "Keine Berechtigung", None),
        id="role",
    ),
    pytest.param(
        lambda p: deps.require_csrf(SimpleNamespace(method="POST"), _session(p)),
        (403, "CSRF-Prüfung fehlgeschlagen", None),
        id="csrf",
    ),
]


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(("reject", "expected"), _REJECTIONS)
async def test_each_rejection_is_a_fresh_exception(monkeypatch, reject, expected):
    async def _nothing(*_args):
        return None

    monkeypatch.setattr(deps, "get_session", _nothing)  # no session cookie / unknown sid
    monkeypatch.setattr(deps, "get_user_by_id", _nothing)  # account deleted meanwhile
    monkeypatch.setattr(deps.csrf, "validate", lambda *_args: False)

    probe = f"Leak-Probe-{uuid.uuid4().hex}"
    raised = []
    for _ in range(2):
        try:
            await reject(probe)
        except HTTPException as exc:
            raised.append((exc, _tb_depth(exc)))
        else:
            pytest.fail("the guard let the request through")
    assert [(e.status_code, e.detail, e.headers) for e, _ in raised] == [expected] * 2
    (first, first_depth), (second, second_depth) = raised

    assert first is not second
    # A reused instance would prepend the second call's frames to the first's.
    assert second_depth == first_depth
    if first.headers is not None:
        assert first.headers is not second.headers

    # Once dropped, nothing holds the guard's frame or the caller's locals any more.
    del raised, first, second
    assert _pinned(probe) == []


# ---- Over the real app -------------------------------------------------------
@pytest.mark.asyncio
async def test_rejected_requests_leave_no_frames_behind(client, create_user, login):
    """Once a rejection is answered, nothing keeps the request's frames (and the
    session id in their locals) alive."""
    unknown_sid = f"Leak-Probe-{uuid.uuid4().hex}"
    r = await client.get("/api/auth/me", headers={"Cookie": f"{SID_COOKIE}={unknown_sid}"})
    assert r.status_code == 401
    assert _pinned(unknown_sid) == []

    assert (await login(client, create_user(must_change_password=True))).status_code == 200
    r = await client.get("/api/jobs")
    assert (r.status_code, r.headers.get("X-Reason")) == (403, "password-change-required")
    assert _pinned(client.cookies[SID_COOKIE]) == []

    assert (await login(client, create_user())).status_code == 200
    sid = client.cookies[SID_COOKIE]
    r = await client.get("/api/admin/users")
    assert (r.status_code, r.json()["detail"]) == (403, "Keine Berechtigung")
    assert _pinned(sid) == []

    r = await client.post("/api/uploads", json={"filename": "a.wav"}, headers={"Origin": ORIGIN})
    assert (r.status_code, r.json()["detail"]) == (403, "CSRF-Prüfung fehlgeschlagen")
    assert _pinned(sid) == []
