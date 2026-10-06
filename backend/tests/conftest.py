"""Integration-test harness.

Spins up REAL PostgreSQL 17 + Redis 7 via testcontainers, runs the Alembic
migrations against Postgres, and drives the FastAPI app in-process through an
httpx ASGITransport so cookies / CSRF / middleware / dependency-injection are all
exercised for real. Only the two genuinely external services — MinIO object
storage and the Celery broker — are faked (in-memory stubs / call recorders).

The container startup and environment wiring happen at MODULE IMPORT time,
before any ``app.*`` module is imported, because ``app.config.settings`` is a
cached singleton and ``app.db`` builds its engines from it at import. Setting the
environment first means the app connects to the throwaway containers.
"""

from __future__ import annotations

import atexit
import os
import pathlib
import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio

# ---------------------------------------------------------------------------
# 1. Bring up throwaway infrastructure BEFORE importing anything from ``app``.
# ---------------------------------------------------------------------------
# Reap containers via our own atexit hook instead of the Ryuk sidecar (avoids an
# extra image pull and a moving part in CI); we stop them explicitly on exit.
os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")

from testcontainers.postgres import PostgresContainer  # noqa: E402
from testcontainers.redis import RedisContainer  # noqa: E402

_PG_IMAGE = os.environ.get("TEST_POSTGRES_IMAGE", "postgres:17-alpine")
_REDIS_IMAGE = os.environ.get("TEST_REDIS_IMAGE", "redis:7-alpine")

_PG = PostgresContainer(
    _PG_IMAGE,
    username="whisperx",
    password="whisperx_test_pw",  # noqa: S106 — throwaway container credential
    dbname="whisperx",
    driver="psycopg",  # psycopg3 (the app's driver); psycopg2 is not installed
)
_REDIS = RedisContainer(_REDIS_IMAGE)

_PG.start()
_REDIS.start()


def _stop_containers() -> None:
    for c in (_REDIS, _PG):
        try:
            c.stop()
        except Exception:  # noqa: BLE001 — best-effort teardown
            pass


atexit.register(_stop_containers)

# ---------------------------------------------------------------------------
# 2. Point app Settings at the containers + set test-friendly cookie/CSRF/limits.
# ---------------------------------------------------------------------------
_PG_HOST = _PG.get_container_host_ip()
_PG_PORT = str(_PG.get_exposed_port(5432))
_REDIS_HOST = _REDIS.get_container_host_ip()
_REDIS_PORT = str(_REDIS.get_exposed_port(6379))

os.environ.update(
    {
        "POSTGRES_HOST": _PG_HOST,
        "POSTGRES_PORT": _PG_PORT,
        "POSTGRES_USER": "whisperx",
        "POSTGRES_PASSWORD": "whisperx_test_pw",
        "POSTGRES_DB": "whisperx",
        "REDIS_HOST": _REDIS_HOST,
        "REDIS_PORT": _REDIS_PORT,
        "REDIS_PASSWORD": "",
        # Signing key for CSRF HMAC + session/TOTP crypto.
        "APP_SECRET_KEY": "test-app-secret-key-do-not-use-in-prod-0123456789",
        # Origin used by the CSRF Origin allowlist and the httpx test client.
        "APP_PUBLIC_URL": "http://testserver",
        # Cookies must not carry the Secure flag or the http test transport drops them.
        "COOKIE_SECURE": "false",
        "ENVIRONMENT": "dev",
        # Keep the per-IP login rate limiter out of the way so the per-account
        # lockout path (also a 429) can be tested in isolation.
        "LOGIN_RATE_PER_MINUTE": "1000",
        "LOGIN_RATE_PER_HOUR": "100000",
        "ACCOUNT_LOCKOUT_THRESHOLD": "5",
        "ACCOUNT_LOCKOUT_WINDOW_SECONDS": "900",
        # Deterministic branding to assert the config-driven endpoint.
        "BRAND_NAME": "Skriptor Test",
        "BRAND_ORG_SHORT": "TST",
        "WHISPERX_ALLOWED_MODELS": "tiny,base,small,medium,large-v3",
        "WHISPERX_DEFAULT_MODEL": "base",
    }
)

# ---------------------------------------------------------------------------
# 3. Migrate the schema (real Alembic against real Postgres) + admin helpers.
# ---------------------------------------------------------------------------
from sqlalchemy import create_engine, text  # noqa: E402

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

_BACKEND_DIR = pathlib.Path(__file__).resolve().parent.parent


def _run_migrations() -> None:
    cfg = Config()  # no .ini: env.py derives the URL from app settings
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    command.upgrade(cfg, "head")


_run_migrations()

# Safe now that the environment is wired and the schema exists.
from app.config import settings  # noqa: E402

# Dedicated sync engine for test-side seeding + truncation (loop-independent).
_admin_engine = create_engine(settings.database_url_sync, future=True)

import redis as _redis_sync  # noqa: E402

_redis_flusher = _redis_sync.Redis(host=_REDIS_HOST, port=int(_REDIS_PORT), db=0)

_TABLES = "audit_events, transcript_artifacts, jobs, users"

# Public constants for the tests.
ORIGIN = "http://testserver"
BASE_URL = "http://testserver"
COMMON_PASSWORD = "Sup3rSecret-Passw0rd!"  # noqa: S105 — test credential
CSRF_COOKIE = settings.effective_csrf_cookie_name  # "__Host-csrftoken"
SID_COOKIE = settings.effective_cookie_name  # "__Host-sid"


def _truncate_all() -> None:
    with _admin_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE TABLE {_TABLES} RESTART IDENTITY CASCADE"))


# Argon2 is intentionally slow; hash each distinct password once and reuse the
# resulting string across users/tests (any valid hash verifies the plaintext).
_HASH_CACHE: dict[str, str] = {}


def _hash_for(password: str) -> str:
    if password not in _HASH_CACHE:
        from app.security.passwords import hash_password

        _HASH_CACHE[password] = hash_password(password)
    return _HASH_CACHE[password]


# ---------------------------------------------------------------------------
# Isolation: fresh DB + Redis before every test.
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _reset_state() -> None:
    _truncate_all()
    _redis_flusher.flushall()
    yield


# ---------------------------------------------------------------------------
# HTTP client driving the real ASGI app in-process.
# ---------------------------------------------------------------------------
@pytest_asyncio.fixture
async def client(_reset_state):
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url=BASE_URL) as c:
        yield c

    # Dispose async resources created in THIS test's event loop so the next test
    # (a fresh loop) never reuses a connection bound to a dead loop.
    from app import redis_client
    from app.db import async_engine

    await async_engine.dispose()
    for factory in (
        redis_client.session_redis,
        redis_client.ratelimit_redis,
        redis_client.pubsub_redis,
    ):
        try:
            await factory().aclose()
        except Exception:  # noqa: BLE001
            pass
        factory.cache_clear()


# ---------------------------------------------------------------------------
# Seeding factories (sync session — no event-loop coupling).
# ---------------------------------------------------------------------------
@pytest.fixture
def create_user():
    def _make(
        *,
        email: str | None = None,
        password: str | None = COMMON_PASSWORD,
        role=None,
        disabled: bool = False,
        must_change_password: bool = False,
        provider=None,
        display_name: str = "Test User",
        totp_enabled: bool = False,
        totp_secret_enc: bytes | None = None,
    ):
        from app.db import SyncSessionLocal
        from app.models import AppRole, IdentityProvider, User

        role = role or AppRole.user
        provider = provider or IdentityProvider.local
        email = (email or f"user-{uuid.uuid4().hex[:10]}@example.com").lower()
        pwd_hash = _hash_for(password) if password else None
        with SyncSessionLocal() as db:
            u = User(
                email=email,
                email_verified=True,
                display_name=display_name,
                password_hash=pwd_hash,
                identity_provider=provider,
                app_role=role,
                disabled=disabled,
                must_change_password=must_change_password,
                totp_enabled=totp_enabled,
                totp_secret_enc=totp_secret_enc,
            )
            db.add(u)
            db.commit()
            db.refresh(u)
            uid = u.id
        return SimpleNamespace(id=uid, id_str=str(uid), email=email, password=password, role=role)

    return _make


@pytest.fixture
def create_job():
    def _make(
        user,
        *,
        status=None,
        original_filename: str = "audio.wav",
        params: dict | None = None,
        idempotency_key: str | None = None,
        input_key: str | None = None,
        artifacts: list[tuple[str, str, int]] | None = None,
    ):
        from app.db import SyncSessionLocal
        from app.models import ArtifactKind, Job, JobStatus, TranscriptArtifact

        status = status or JobStatus.pending
        params = params or {
            "model": "tiny",
            "language": None,
            "diarize": False,
            "min_speakers": None,
            "max_speakers": None,
            "align": True,
            "output_formats": ["txt"],
            "batch_size": 8,
        }
        input_key = input_key or f"uploads/{user.id}/{uuid.uuid4()}/source.wav"
        with SyncSessionLocal() as db:
            j = Job(
                user_id=user.id,
                original_filename=original_filename,
                status=status,
                params=params,
                input_key=input_key,
                idempotency_key=idempotency_key,
                progress=0,
            )
            db.add(j)
            db.commit()
            db.refresh(j)
            jid = j.id
            if artifacts:
                for kind, obj_key, nbytes in artifacts:
                    db.add(
                        TranscriptArtifact(
                            job_id=jid,
                            kind=ArtifactKind(kind),
                            object_key=obj_key,
                            bytes=nbytes,
                        )
                    )
                db.commit()
        return SimpleNamespace(
            id=jid, id_str=str(jid), user_id=user.id, status=status, input_key=input_key
        )

    return _make


# ---------------------------------------------------------------------------
# Login helper + CSRF header helper.
# ---------------------------------------------------------------------------
@pytest.fixture
def login():
    async def _login(client, user, *, totp_code: str | None = None):
        body: dict = {"email": user.email, "password": user.password}
        if totp_code is not None:
            body["totp_code"] = totp_code
        return await client.post("/api/auth/login", json=body, headers={"Origin": ORIGIN})

    return _login


def _csrf_headers(client, *, origin: str = ORIGIN, extra: dict | None = None) -> dict:
    """Build headers for a mutating request: echo the CSRF cookie + a valid Origin."""
    headers = {"Origin": origin}
    token = client.cookies.get(CSRF_COOKIE)
    if token is not None:
        headers["X-CSRF-Token"] = token
    if extra:
        headers.update(extra)
    return headers


@pytest.fixture
def csrf_headers():
    """Callable: csrf_headers(client, origin=..., extra=...) -> header dict."""
    return _csrf_headers


# ---------------------------------------------------------------------------
# Fake MinIO — in-memory object store / URL signer / recorder.
# ---------------------------------------------------------------------------
class _FakeObject:
    """Stand-in for the urllib3 response returned by ``open_object``."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.closed = False
        self.released = False

    def stream(self, amt: int = 64 * 1024):
        for i in range(0, len(self.data), amt):
            yield self.data[i : i + amt]

    def close(self) -> None:
        self.closed = True

    def release_conn(self) -> None:
        self.released = True


class FakeMinio:
    def __init__(self) -> None:
        self.sizes: dict[tuple[str, str], int] = {}
        self.objects: dict[tuple[str, str], bytes] = {}
        self.opened: list[_FakeObject] = []
        self.presigned_puts: list[tuple[str, str]] = []
        self.presigned_gets: list[tuple[str, str, str | None]] = []
        self.removed_prefixes: list[tuple[str, str]] = []
        self.fput_calls: list[tuple[str, str, str]] = []
        self.ensure_buckets_calls = 0

    def ensure_buckets(self) -> None:
        self.ensure_buckets_calls += 1

    def presigned_put(self, bucket: str, key: str, expires: int | None = None) -> str:
        self.presigned_puts.append((bucket, key))
        return f"http://minio.test/{bucket}/{key}?X-Amz-Signature=fake"

    def presigned_get(
        self,
        bucket: str,
        key: str,
        expires: int | None = None,
        download_name: str | None = None,
    ) -> str:
        self.presigned_gets.append((bucket, key, download_name))
        return f"http://minio.test/{bucket}/{key}?X-Amz-Signature=fake"

    def stat_size(self, bucket: str, key: str) -> int | None:
        return self.sizes.get((bucket, key))

    def set_size(self, bucket: str, key: str, size: int) -> None:
        self.sizes[(bucket, key)] = size

    def remove_prefix(self, bucket: str, prefix: str) -> None:
        self.removed_prefixes.append((bucket, prefix))

    def fput(
        self, bucket: str, key: str, src_path: str, content_type: str = "application/octet-stream"
    ) -> None:
        self.fput_calls.append((bucket, key, src_path))

    def set_object(self, bucket: str, key: str, data: bytes) -> None:
        self.objects[(bucket, key)] = data

    def open_object(self, bucket: str, key: str) -> _FakeObject:
        obj = _FakeObject(self.objects[(bucket, key)])
        self.opened.append(obj)
        return obj


@pytest.fixture(autouse=True)
def fake_minio(monkeypatch):
    from app.storage import minio_client

    fake = FakeMinio()
    for name in (
        "ensure_buckets",
        "presigned_put",
        "presigned_get",
        "stat_size",
        "remove_prefix",
        "fput",
        "open_object",
    ):
        monkeypatch.setattr(minio_client, name, getattr(fake, name))
    return fake


# ---------------------------------------------------------------------------
# Fake Celery — record enqueue + revoke instead of touching a broker.
# ---------------------------------------------------------------------------
class FakeCelery:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.revoked: list[str] = []

    def send_task(self, name, args=None, task_id=None, queue=None, **kwargs):
        self.sent.append({"name": name, "args": args, "task_id": task_id, "queue": queue})

    def revoke(self, task_id, **kwargs):
        self.revoked.append(str(task_id))


@pytest.fixture(autouse=True)
def fake_celery(monkeypatch):
    from app.transcription.celery_app import celery_app

    fake = FakeCelery()
    monkeypatch.setattr(celery_app, "send_task", fake.send_task)
    monkeypatch.setattr(celery_app.control, "revoke", fake.revoke)
    return fake
