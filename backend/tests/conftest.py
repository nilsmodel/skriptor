"""Integration-test harness.

Spins up REAL PostgreSQL 17 + Redis 7 via testcontainers, runs the Alembic
migrations against Postgres, and drives the FastAPI app in-process through an
httpx ASGITransport so cookies / CSRF / middleware / dependency-injection are all
exercised for real. Only the two genuinely external services — MinIO object
storage and the Celery broker — are faked (in-memory stubs / call recorders).

The environment wiring happens at MODULE IMPORT time, before any ``app.*``
module is imported, because ``app.config.settings`` is a cached singleton and
``app.db`` builds its engines from it at import. The containers themselves start
lazily (session fixture ``_infra``) on host ports reserved here, so tests marked
``unit`` never need Docker. Without a reachable Docker daemon all other tests are
skipped (CI sets ``TEST_REQUIRE_DOCKER=true`` to fail instead).
"""

from __future__ import annotations

import os
import pathlib
import secrets
import socket
import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio

# ---------------------------------------------------------------------------
# 1. Pick the throwaway infrastructure BEFORE importing anything from ``app``.
# ---------------------------------------------------------------------------
# Reap containers in the ``_infra`` teardown instead of the Ryuk sidecar (avoids
# an extra image pull and a moving part in CI).
os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")

from docker.errors import DockerException  # noqa: E402
from testcontainers.community.postgres import PostgresContainer  # noqa: E402
from testcontainers.community.redis import RedisContainer  # noqa: E402

# Same image references as docker-compose.yml (guarded by tests/test_image_pins.py).
_PG_IMAGE = os.environ.get(
    "TEST_POSTGRES_IMAGE",
    "postgres:17.12-alpine@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73",
)
_REDIS_IMAGE = os.environ.get(
    "TEST_REDIS_IMAGE",
    "redis:7.4.12-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe",
)
# CI sets this: a missing Docker daemon must fail the run there, not skip tests.
_REQUIRE_DOCKER = os.environ.get("TEST_REQUIRE_DOCKER", "").lower() == "true"
_docker_unavailable: list[str] = []  # skip reason, reported once in the summary


def _reserve_ports() -> tuple[int, int]:
    """Two free host ports (released again before Docker binds them)."""
    with socket.socket() as a, socket.socket() as b:
        a.bind(("127.0.0.1", 0))
        b.bind(("127.0.0.1", 0))
        return a.getsockname()[1], b.getsockname()[1]


# Fixed host ports: the app's engines are built from them at import, long before
# the containers start (assumes a local Docker daemon: Docker Desktop, CI runner).
# The containers publish them on loopback only and get fresh passwords per test
# session: a developer's machine must not offer them to its network.
_DB_HOST = "127.0.0.1"
_PG_PORT, _REDIS_PORT = _reserve_ports()
_PG_PASSWORD = secrets.token_hex(16)
_REDIS_PASSWORD = secrets.token_hex(16)

# ---------------------------------------------------------------------------
# 2. Point app Settings at the containers + set test-friendly cookie/CSRF/limits.
# ---------------------------------------------------------------------------
# Signing key for CSRF HMAC + session/TOTP crypto. A statement of its own: Bandit applies
# a nosec comment to the whole dict, so in the one below it would hide any secret.
_APP_SECRET_KEY = "test-app-secret-key-do-not-use-in-prod-0123456789"  # nosec B105  # test-only signing key
os.environ.update(
    {
        "POSTGRES_HOST": _DB_HOST,
        "POSTGRES_PORT": str(_PG_PORT),
        "POSTGRES_USER": "whisperx",
        "POSTGRES_PASSWORD": _PG_PASSWORD,
        "POSTGRES_DB": "whisperx",
        "REDIS_HOST": _DB_HOST,
        "REDIS_PORT": str(_REDIS_PORT),
        "REDIS_PASSWORD": _REDIS_PASSWORD,
        "APP_SECRET_KEY": _APP_SECRET_KEY,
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
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from alembic import command  # noqa: E402

_BACKEND_DIR = pathlib.Path(__file__).resolve().parent.parent


def _run_migrations() -> None:
    cfg = Config()  # no .ini: env.py derives the URL from app settings
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    command.upgrade(cfg, "head")


# Safe now that the environment is wired (the schema follows in ``_infra``).
from app.config import settings  # noqa: E402

# Dedicated sync engine for test-side seeding + truncation (loop-independent).
_admin_engine = create_engine(settings.database_url_sync, future=True)

import redis as _redis_sync  # noqa: E402

_redis_flusher = _redis_sync.Redis(host=_DB_HOST, port=_REDIS_PORT, db=0, password=_REDIS_PASSWORD)

_TABLES = (
    "audit_events, transcript_artifacts, jobs, users, runtime_settings, retention_runs, "
    "erasure_journal"
)

# Public constants for the tests.
ORIGIN = "http://testserver"
BASE_URL = "http://testserver"
COMMON_PASSWORD = "Sup3rSecret-Passw0rd!"  # noqa: S105 — test credential  # nosec B105
# A TOTP secret of 160 bits like the ones app.security.totp.generate_secret() makes:
# the published example JBSWY3DPEHPK3PXP twice (once is 80 bits, and pyotp warns
# about any secret below 128).
TOTP_SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"  # noqa: S105 — test secret  # nosec B105
CSRF_COOKIE = settings.effective_csrf_cookie_name  # "__Host-csrftoken"
SID_COOKIE = settings.effective_cookie_name  # "__Host-sid"


def _truncate_all() -> None:
    from sqlalchemy.dialects.postgresql import insert

    from app.models import RuntimeSettings
    from app.runtime_settings import seed_values

    with _admin_engine.begin() as conn:
        # The constant table list: TRUNCATE takes identifiers, no bind parameters.
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
        conn.execute(text(f"TRUNCATE TABLE {_TABLES} RESTART IDENTITY CASCADE"))
        # Every test starts like a fresh installation: settings row from the env.
        conn.execute(insert(RuntimeSettings).values(**seed_values(has_accounts=False)))


# Argon2 is intentionally slow; hash each distinct password once and reuse the
# resulting string across users/tests (any valid hash verifies the plaintext).
_HASH_CACHE: dict[str, str] = {}


def _hash_for(password: str) -> str:
    if password not in _HASH_CACHE:
        from app.security.passwords import hash_password

        _HASH_CACHE[password] = hash_password(password)
    return _HASH_CACHE[password]


def pytest_configure(config) -> None:
    config.addinivalue_line("markers", "unit: pure-logic test, needs no Docker/Postgres/Redis")


def pytest_terminal_summary(terminalreporter) -> None:
    if _docker_unavailable:
        terminalreporter.write_line(
            f"Integration tests SKIPPED: Docker unavailable ({_docker_unavailable[0]}). "
            "Only tests marked 'unit' ran; start Docker to run the full suite.",
            yellow=True,
        )


# ---------------------------------------------------------------------------
# Infrastructure: started on first use, once per session; skipped without Docker.
# ---------------------------------------------------------------------------
@pytest.fixture(scope="session")
def _infra():
    try:
        # The Docker client connects here: the first point a missing daemon shows.
        pg = PostgresContainer(
            _PG_IMAGE,
            username="whisperx",
            password=_PG_PASSWORD,
            dbname="whisperx",
            driver="psycopg",  # psycopg3 (the app's driver); psycopg2 is not installed
        )
        redis = RedisContainer(_REDIS_IMAGE, password=_REDIS_PASSWORD)
        # Loopback only: the Docker SDK takes (host_ip, port), while with_bind_ports
        # would publish on every interface of the host.
        pg.ports["5432"] = (_DB_HOST, _PG_PORT)
        redis.ports["6379"] = (_DB_HOST, _REDIS_PORT)
    except DockerException as exc:
        if _REQUIRE_DOCKER:
            raise
        _docker_unavailable.append(str(exc))
        pytest.skip(f"Docker unavailable: {exc}")
    try:
        pg.start()
        redis.start()
        _run_migrations()
        yield
    finally:
        for c in (redis, pg):
            try:
                c.stop()
            except Exception:  # noqa: BLE001 — best-effort teardown  # nosec B110
                pass


# ---------------------------------------------------------------------------
# Isolation: fresh DB + Redis before every test not marked ``unit``.
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _reset_state(request) -> None:
    if request.node.get_closest_marker("unit") is None:
        request.getfixturevalue("_infra")  # starts the containers on first use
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
        except Exception:  # noqa: BLE001  # nosec B110  # best-effort close, cache_clear() follows
            pass
        factory.cache_clear()


# ---------------------------------------------------------------------------
# Seeding factories (sync session — no event-loop coupling).
# ---------------------------------------------------------------------------
@pytest.fixture
def create_user():
    # The default is COMMON_PASSWORD, the test users' password (test database only).
    # nosemgrep: python.lang.security.audit.hardcoded-password-default-argument.hardcoded-password-default-argument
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
        last_activity_at=None,
        deletion_requested_at=None,
        deletion_requested_by=None,
        approval_status=None,
    ):
        from app.db import SyncSessionLocal
        from app.models import AppRole, ApprovalStatus, IdentityProvider, User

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
                deletion_requested_at=deletion_requested_at,
                deletion_requested_by=deletion_requested_by
                or ("admin" if deletion_requested_at is not None else None),
                approval_status=approval_status or ApprovalStatus.approved,
            )
            if last_activity_at is not None:
                u.last_activity_at = last_activity_at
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
        created_at=None,
        finished_at=None,
        updated_at=None,
        media_purged_at=None,
        artifacts_purged_at=None,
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
                finished_at=finished_at,
                media_purged_at=media_purged_at,
                artifacts_purged_at=artifacts_purged_at,
            )
            # Explicit timestamps (retention cutoffs); the server defaults otherwise.
            if created_at is not None:
                j.created_at = created_at
            if updated_at is not None:
                j.updated_at = updated_at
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
        self.mtimes: dict[tuple[str, str], object] = {}
        self.opened: list[_FakeObject] = []
        self.presigned_puts: list[tuple[str, str]] = []
        self.presigned_gets: list[tuple[str, str, str | None]] = []
        # Strict deletions that succeeded: (bucket, prefix) / (bucket, key).
        self.removed_prefixes: list[tuple[str, str]] = []
        self.removed_objects: list[tuple[str, str]] = []
        # Error injection: deletions under these prefixes raise StorageError.
        self.fail_prefixes: set[str] = set()
        # Lifecycle recorder: bucket -> {prefix: days}; no entry = no rule. Rules
        # set by hand (e.g. the former minio-init rules) use other prefixes.
        self.lifecycle: dict[str, dict[str, int]] = {}
        # Error injection: lifecycle calls on these buckets fail.
        self.fail_lifecycle: set[str] = set()
        self.fput_calls: list[tuple[str, str, str]] = []
        self.ensure_buckets_calls = 0
        self.ping_calls = 0
        self.ping_error: Exception | None = None  # set to make the readiness probe fail

    def ensure_buckets(self) -> None:
        self.ensure_buckets_calls += 1

    def ping(self) -> None:
        self.ping_calls += 1
        if self.ping_error is not None:
            raise self.ping_error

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

    def object_exists(self, bucket: str, key: str) -> bool:
        self._check_failure(key)
        return (bucket, key) in self.objects or (bucket, key) in self.sizes

    def set_size(self, bucket: str, key: str, size: int) -> None:
        self.sizes[(bucket, key)] = size

    def _check_failure(self, key_or_prefix: str) -> None:
        from app.storage.minio_client import StorageError

        if any(key_or_prefix.startswith(p) for p in self.fail_prefixes):
            raise StorageError("injected storage failure")

    def remove_prefix_strict(self, bucket: str, prefix: str) -> int:
        from app.storage.minio_client import _check_prefix

        _check_prefix(prefix)  # the real guard against deleting a whole bucket
        self._check_failure(prefix)
        gone = [
            k for k in {*self.objects, *self.sizes} if k[0] == bucket and k[1].startswith(prefix)
        ]
        for k in gone:
            self.objects.pop(k, None)
            self.sizes.pop(k, None)
            self.mtimes.pop(k, None)
        self.removed_prefixes.append((bucket, prefix))
        return len(gone)

    def remove_object(self, bucket: str, key: str) -> None:
        self._check_failure(key)
        for store in (self.objects, self.sizes, self.mtimes):
            store.pop((bucket, key), None)
        self.removed_objects.append((bucket, key))

    def iter_objects(self, bucket: str, prefix: str, *, older_than=None):
        from app.storage.minio_client import StoredObject

        for b, key in sorted({*self.objects, *self.sizes}):
            if b != bucket or not key.startswith(prefix):
                continue
            mtime = self.mtimes.get((b, key))
            if older_than is not None and (mtime is None or mtime >= older_than):
                continue
            size = self.sizes.get((b, key), len(self.objects.get((b, key), b"")))
            yield StoredObject(key, size, mtime)

    def get_lifecycle_status(self, bucket: str, rules) -> str:
        if bucket in self.fail_lifecycle:
            return "error"
        current = self.lifecycle.get(bucket)
        if not rules:
            return "ok" if not current else "drift"
        if not current:
            return "missing"
        return "ok" if current == dict(rules) else "drift"

    def reconcile_lifecycle(self, bucket: str, rules) -> str:
        from app.storage.minio_client import StorageError

        if bucket in self.fail_lifecycle:
            raise StorageError("injected lifecycle failure")
        if rules:
            self.lifecycle[bucket] = dict(rules)
        else:
            self.lifecycle.pop(bucket, None)
        return "ok"

    def put_object(self, bucket: str, key: str, data: bytes = b"x", mtime=None) -> None:
        """Seed a stored object (the worker's upload, a browser's PUT)."""
        self.objects[(bucket, key)] = data
        self.sizes[(bucket, key)] = len(data)
        if mtime is not None:
            self.mtimes[(bucket, key)] = mtime

    def keys(self, bucket: str, prefix: str = "") -> list[str]:
        return sorted(
            k for b, k in {*self.objects, *self.sizes} if b == bucket and k.startswith(prefix)
        )

    def fput(
        self, bucket: str, key: str, src_path: str, content_type: str = "application/octet-stream"
    ) -> None:
        self.fput_calls.append((bucket, key, src_path))

    def set_object(self, bucket: str, key: str, data: bytes) -> None:
        self.objects[(bucket, key)] = data

    def open_object(self, bucket: str, key: str) -> _FakeObject:
        from app.storage.minio_client import ObjectGone

        if (bucket, key) not in self.objects:
            raise ObjectGone(bucket)
        obj = _FakeObject(self.objects[(bucket, key)])
        self.opened.append(obj)
        return obj


@pytest.fixture(autouse=True)
def fake_minio(monkeypatch):
    from app.storage import minio_client

    fake = FakeMinio()
    for name in (
        "ensure_buckets",
        "ping",
        "presigned_put",
        "presigned_get",
        "stat_size",
        "object_exists",
        "remove_prefix_strict",
        "remove_object",
        "iter_objects",
        "get_lifecycle_status",
        "reconcile_lifecycle",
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
