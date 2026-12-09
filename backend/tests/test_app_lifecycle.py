"""The API process around its routes (app/main.py): the startup warnings, an admin
bootstrap that fails without blocking the start, the shutdown that lets cancelled
requests finish their cleanup (and does not wait for tasks still running), and
/api/readyz naming the backing service that is down (by error type only: no hosts,
ports or credentials)."""

from __future__ import annotations

import asyncio

import pytest
import redis.exceptions
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import ProgrammingError
from structlog.testing import capture_logs

from app import main, tempfiles
from app.auth import bootstrap
from app.config import settings

pytestmark = pytest.mark.unit


class _Engine:
    """Stands in for the async engine: counts dispose(), optionally refuses connections."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.disposed = 0

    async def dispose(self) -> None:
        self.disposed += 1

    def connect(self):
        raise self.error


class _Redis:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    async def ping(self) -> bool:
        if self.error is not None:
            raise self.error
        return True


async def _bootstrap_ok() -> None:
    return None


@pytest.fixture
def quiet_start(monkeypatch, tmp_path) -> _Engine:
    """A lifespan without side effects: logging stays as the tests configured it, the
    staging dir is empty, the engine is a stand-in."""
    monkeypatch.setattr(main, "configure_logging", lambda: None)
    monkeypatch.setattr(tempfiles, "UPLOAD_TMPDIR", str(tmp_path))
    engine = _Engine()
    monkeypatch.setattr(main, "async_engine", engine)
    return engine


# ---- startup and shutdown ------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("local_login", "oidc", "warned"),
    [(False, False, True), (False, True, False), (True, False, False)],
)
async def test_sso_only_without_sso_keeps_the_password_login_and_says_so(
    quiet_start, monkeypatch, local_login, oidc, warned
):
    monkeypatch.setattr(settings, "local_login_enabled", local_login)
    monkeypatch.setattr(settings, "oidc_enabled", oidc)
    monkeypatch.setattr(bootstrap, "bootstrap_admin", _bootstrap_ok)
    with capture_logs() as logs:
        async with main.lifespan(main.app):
            pass
    events = [e["event"] for e in logs]
    assert events[0] == "startup" and events[-1] == "shutdown"
    assert logs[0]["local_login"] is (local_login or not oidc)
    kept_on = [e for e in logs if e["event"] == "local_login_kept_on"]
    assert kept_on == (
        [{"event": "local_login_kept_on", "reason": "oidc_disabled", "log_level": "warning"}]
        if warned
        else []
    )
    assert quiet_start.disposed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("locale", "warned"), [("en", False), ("fr", False), ("es", True)])
async def test_a_default_locale_the_interface_lacks_is_named_at_startup(
    quiet_start, monkeypatch, locale, warned
):
    monkeypatch.setattr(settings, "default_locale", locale)
    monkeypatch.setattr(bootstrap, "bootstrap_admin", _bootstrap_ok)
    with capture_logs() as logs:
        async with main.lifespan(main.app):
            pass  # the API starts all the same
    events = [e["event"] for e in logs]
    assert events[0] == "startup" and events[-1] == "shutdown"
    unsupported = [e for e in logs if e["event"] == "default_locale_unsupported"]
    assert unsupported == (
        [
            {
                "event": "default_locale_unsupported",
                "value": "es",
                "using": "de",
                "offered": ["de", "en", "fr"],
                "log_level": "warning",
            }
        ]
        if warned
        else []
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        # Migrations not applied yet.
        ProgrammingError(
            "SELECT users.id FROM users", {}, Exception('relation "users" does not exist')
        ),
        # The database is not reachable yet.
        ConnectionRefusedError(111, "Connection refused"),
    ],
    ids=["schema-missing", "database-down"],
)
async def test_a_failing_admin_bootstrap_does_not_block_the_start(quiet_start, monkeypatch, error):
    async def _broken() -> None:
        raise error

    monkeypatch.setattr(bootstrap, "bootstrap_admin", _broken)
    served = False
    with capture_logs() as logs:
        async with main.lifespan(main.app):
            served = True
    assert served
    assert [e for e in logs if e["event"] == "bootstrap_admin_skipped"] == [
        {"event": "bootstrap_admin_skipped", "error": str(error), "log_level": "warning"}
    ]
    assert quiet_start.disposed == 1  # the shutdown still runs


@pytest.mark.asyncio
async def test_shutdown_waits_for_the_cleanup_of_cancelled_requests():
    started = asyncio.Event()
    cleaned: list[str] = []

    async def _upload() -> None:
        try:
            started.set()
            await asyncio.Event().wait()  # a stalled client
        except asyncio.CancelledError:
            await asyncio.sleep(0)  # cleanup that needs the loop again
            cleaned.append("staging file deleted")
            raise

    task = asyncio.create_task(_upload())
    await started.wait()
    task.cancel()  # what uvicorn does once the graceful timeout has passed

    await main._await_cancelled_requests()

    assert cleaned == ["staging file deleted"]
    assert task.cancelled()


@pytest.mark.asyncio
async def test_shutdown_wait_for_cancelled_requests_is_bounded(monkeypatch):
    monkeypatch.setattr(main, "_CANCELLED_REQUEST_CLEANUP_SECONDS", 0)
    started, release = asyncio.Event(), asyncio.Event()

    async def _stuck_cleanup() -> None:
        try:
            started.set()
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()  # a cleanup that hangs
            raise

    task = asyncio.create_task(_stuck_cleanup())
    await started.wait()
    task.cancel()

    await main._await_cancelled_requests()  # returns although the cleanup hangs

    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_shutdown_does_not_wait_for_tasks_that_were_not_cancelled():
    # E.g. uvicorn's own server task waiting on the lifespan, or an open stream.
    running = asyncio.create_task(asyncio.Event().wait())
    started = asyncio.Event()
    cleaned: list[str] = []

    async def _upload() -> None:
        try:
            started.set()
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0)
            cleaned.append("staging file deleted")
            raise

    cancelled = asyncio.create_task(_upload())
    await started.wait()
    cancelled.cancel()
    try:
        # The bound stays at its default (10 s): waiting for the live task as well
        # would run into it and delay every stop.
        await asyncio.wait_for(main._await_cancelled_requests(), timeout=1)
        assert cleaned == ["staging file deleted"]
        assert not running.done()  # left alone
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)


# ---- /api/readyz ------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("engine_error", "redis_error", "checks"),
    [
        (
            ConnectionRefusedError("db:5432 user=whisperx"),
            None,
            {"postgres": "error: ConnectionRefusedError", "redis": "ok", "minio": "ok"},
        ),
        (
            None,
            redis.exceptions.ConnectionError("redis:6379 AUTH failed"),
            {"postgres": "ok", "redis": "error: ConnectionError", "minio": "ok"},
        ),
    ],
)
async def test_readyz_names_the_service_that_is_down(
    monkeypatch, fake_minio, engine_error, redis_error, checks
):
    class _Conn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc) -> None:
            return None

        async def execute(self, statement) -> None:
            return None

    engine = _Engine(engine_error)
    if engine_error is None:
        engine.connect = _Conn  # a healthy connection
    monkeypatch.setattr(main, "async_engine", engine)
    monkeypatch.setattr(main, "session_redis", lambda: _Redis(redis_error))

    async with AsyncClient(
        transport=ASGITransport(app=main.create_app()), base_url="http://testserver"
    ) as c:
        r = await c.get("/api/readyz")

    assert r.status_code == 503
    assert r.json() == {"status": "degraded", "checks": checks}
    assert fake_minio.ping_calls == 1  # one failing service does not skip the others
    for internal in ("5432", "6379", "whisperx", "AUTH"):
        assert internal not in r.text
