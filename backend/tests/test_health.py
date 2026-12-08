"""Health: /api/readyz covers MinIO; container healthchecks of caddy, minio and workers."""

from __future__ import annotations

import asyncio
import os
import pathlib
import re
import socket
import subprocess  # nosec B404  # test harness: fixed argv lists, no shell
import sys
import threading
import time

import pytest
import redis
import urllib3
import yaml

from app.config import settings
from app.storage import minio_client
from app.storage.minio_client import ping as real_ping  # the autouse fake replaces the attribute
from app.transcription import celery_app as celery_module

REPO = pathlib.Path(__file__).resolve().parents[2]
BACKEND = pathlib.Path(__file__).resolve().parents[1]
COMPOSE = yaml.safe_load((REPO / "docker-compose.yml").read_text())["services"]


# ---- /api/readyz -----------------------------------------------------------
@pytest.mark.asyncio
async def test_readyz_checks_minio_off_the_event_loop(client, fake_minio, monkeypatch):
    seen: list[int] = []

    def _ping() -> None:
        seen.append(threading.get_ident())
        fake_minio.ping()

    monkeypatch.setattr(minio_client, "ping", _ping)
    r = await client.get("/api/readyz")
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "ok", "checks": {"postgres": "ok", "redis": "ok", "minio": "ok"}}
    assert fake_minio.ping_calls == 1
    assert threading.get_ident() not in seen  # minio-py blocks: never on the loop thread


@pytest.mark.asyncio
async def test_readyz_degraded_when_minio_fails(client, fake_minio):
    fake_minio.ping_error = minio_client.BucketMissing(settings.minio_bucket_transcripts)
    r = await client.get("/api/readyz")
    assert r.status_code == 503
    assert r.json() == {
        "status": "degraded",
        "checks": {"postgres": "ok", "redis": "ok", "minio": "error: BucketMissing"},
    }


# ---- MinIO probe (no Docker) -------------------------------------------------
class _StubClient:
    def __init__(self, existing: set[str]) -> None:
        self.existing = existing
        self.asked: list[str] = []

    def bucket_exists(self, bucket: str) -> bool:
        self.asked.append(bucket)
        return bucket in self.existing


@pytest.mark.unit
def test_ping_requires_both_buckets(monkeypatch):
    up, tr = settings.minio_bucket_uploads, settings.minio_bucket_transcripts
    stub = _StubClient({up, tr})
    monkeypatch.setattr(minio_client, "_probe_client", lambda: stub)
    real_ping()
    assert stub.asked == [up, tr]

    monkeypatch.setattr(minio_client, "_probe_client", lambda: _StubClient({up}))
    with pytest.raises(minio_client.BucketMissing, match=tr):
        real_ping()


@pytest.fixture
def probe_endpoint(monkeypatch):
    """Point a fresh probe client at 127.0.0.1:<port> (short timeouts for the test)."""

    def _use(port: int) -> None:
        monkeypatch.setattr(settings, "minio_endpoint_internal", f"127.0.0.1:{port}")
        monkeypatch.setattr(settings, "minio_secure_internal", False)
        monkeypatch.setattr(minio_client, "_PROBE_TIMEOUT", urllib3.Timeout(connect=0.3, read=0.3))
        minio_client._probe_client.cache_clear()

    yield _use
    minio_client._probe_client.cache_clear()


@pytest.mark.unit
def test_probe_fails_fast_when_minio_is_down(probe_endpoint):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # closed again: connection refused
    probe_endpoint(port)
    started = time.monotonic()
    with pytest.raises(urllib3.exceptions.HTTPError):
        real_ping()
    # minio-py's default client retries 5x with backoff here (about 6 s).
    assert time.monotonic() - started < 1.0


@pytest.mark.unit
def test_probe_times_out_when_minio_hangs(probe_endpoint):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()  # the kernel accepts the connection, nobody ever answers
        probe_endpoint(s.getsockname()[1])
        started = time.monotonic()
        with pytest.raises(urllib3.exceptions.HTTPError):
            real_ping()
        # One read timeout, no retry (the default client would wait 5 min, 6 times).
        assert time.monotonic() - started < 1.5


@pytest.mark.unit
@pytest.mark.asyncio
async def test_ping_async_runs_off_loop_and_is_bounded(monkeypatch):
    limit = minio_client._PROBE_LIMITER.total_tokens
    loop_thread = threading.get_ident()
    together = threading.Barrier(limit, timeout=5)  # passes only with `limit` runs inside
    lock = threading.Lock()
    state = {"running": 0, "peak": 0, "threads": set()}

    def _ping() -> None:
        with lock:
            state["running"] += 1
            state["peak"] = max(state["peak"], state["running"])
            state["threads"].add(threading.get_ident())
        together.wait()
        time.sleep(0.02)
        with lock:
            state["running"] -= 1

    monkeypatch.setattr(minio_client, "ping", _ping)
    await asyncio.gather(*(minio_client.ping_async() for _ in range(3 * limit)))
    assert loop_thread not in state["threads"]
    assert state["peak"] == limit


# ---- Worker heartbeat --------------------------------------------------------
@pytest.mark.unit
def test_heartbeat_step_registered_and_touches_file(tmp_path, monkeypatch):
    assert celery_module.WorkerHeartbeat in celery_module.celery_app.steps["consumer"]
    hb = tmp_path / "worker-heartbeat"
    monkeypatch.setattr(celery_module, "HEARTBEAT_FILE", str(hb))
    celery_module.touch_heartbeat()
    assert hb.exists()
    os.utime(hb, (0, 0))
    celery_module.touch_heartbeat()
    assert time.time() - hb.stat().st_mtime < 60


def _worker_probe(service: str, heartbeat: pathlib.Path) -> int:
    """Run the compose healthcheck of a worker service against ``heartbeat``."""
    test = COMPOSE[service]["healthcheck"]["test"]
    assert test[:3] == ["CMD", "python", "-c"]
    assert repr(celery_module.HEARTBEAT_FILE) in test[3]
    code = test[3].replace(repr(celery_module.HEARTBEAT_FILE), repr(str(heartbeat)))
    return subprocess.run([sys.executable, "-c", code], capture_output=True).returncode  # nosec B603  # test: fixed interpreter, compose healthcheck code


@pytest.mark.unit
@pytest.mark.parametrize("service", ["worker", "worker-gpu"])
def test_worker_healthcheck_checks_heartbeat_age(service, tmp_path):
    max_age = int(re.search(r"> (\d+)\)$", COMPOSE[service]["healthcheck"]["test"][3]).group(1))
    # Several missed beats before the check fails (a busy host may delay one).
    assert max_age >= 4 * celery_module.HEARTBEAT_SECONDS

    hb = tmp_path / "worker-heartbeat"
    assert _worker_probe(service, hb) != 0  # not written yet (worker not connected)
    hb.touch()
    assert _worker_probe(service, hb) == 0
    for age, expected in ((max_age - 10, 0), (max_age + 10, 1)):
        os.utime(hb, (time.time() - age,) * 2)
        assert _worker_probe(service, hb) == expected, age


def _wait_for(condition, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_worker_heartbeat_survives_broker_reconnect(tmp_path):
    """A real worker (prefork, test Redis as broker) keeps its heartbeat across a
    reconnect: Celery clears the shared timer then, so a step that scheduled its
    timer only once (worker blueprint) would fall silent for good."""
    hb = tmp_path / "worker-heartbeat"
    log_path = tmp_path / "worker.log"
    script = (
        "import sys\n"
        "from app.transcription import celery_app as m\n"
        "m.HEARTBEAT_FILE, m.HEARTBEAT_SECONDS = sys.argv[1], 0.2\n"
        "m.celery_app.worker_main(['worker', '--pool=prefork', '--concurrency=1',"
        " '-Q', m.QUEUE, '-n', 'hbtest@%h', '--without-mingle', '--without-gossip',"
        " '--loglevel=INFO'])\n"
    )
    # The environment (from conftest) points the worker's settings at the test Redis.
    with log_path.open("w") as log:
        proc = subprocess.Popen(  # nosec B603  # test: fixed interpreter and script
            [sys.executable, "-c", script, str(hb)],
            cwd=BACKEND,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    try:
        assert _wait_for(hb.exists), log_path.read_text()[-3000:]

        # Drop the worker's consuming connection (blocked in BRPOP) on the server side.
        r = redis.Redis(
            host=settings.redis_host, port=settings.redis_port, password=settings.redis_password
        )

        def _consuming() -> list[str]:
            return [c["id"] for c in r.client_list() if c["cmd"] == "brpop"]

        assert _wait_for(lambda: bool(_consuming())), log_path.read_text()[-3000:]
        for client_id in _consuming():
            r.client_kill_filter(_id=client_id)
        r.close()
        killed_at = time.time()

        assert _wait_for(lambda: "Connection to broker lost" in log_path.read_text())
        assert _wait_for(lambda: hb.stat().st_mtime > killed_at + 1.0), log_path.read_text()[-3000:]
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


# ---- Caddy -------------------------------------------------------------------
@pytest.mark.unit
def test_caddy_healthcheck_hits_loopback_site_in_both_caddyfiles():
    url = COMPOSE["caddy"]["healthcheck"]["test"][-1]
    m = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/", url)
    assert m, url
    port = m.group(1)
    # Never published on the host.
    assert not any(f":{port}" in str(p) for p in COMPOSE["caddy"]["ports"])
    for name in ("Caddyfile", "Caddyfile.subpath"):
        text = (REPO / "caddy" / name).read_text()
        block = re.search(rf"^:{port} \{{\n(.*?)^\}}", text, re.M | re.S)
        assert block, f"{name}: no :{port} site"
        assert "\tbind 127.0.0.1\n" in block.group(1), name


@pytest.mark.unit
def test_minio_healthcheck_is_status_only():
    assert "/minio/health/live" in COMPOSE["minio"]["healthcheck"]["test"][-1]
    # minio-init waits on its own; a failing probe must never block the stack.
    assert COMPOSE["minio-init"]["depends_on"]["minio"]["condition"] == "service_started"
