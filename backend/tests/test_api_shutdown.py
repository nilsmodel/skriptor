"""Deploys stop the api with SIGTERM; an unfinished proxy upload must not leak.

The api image sets UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN (backend/Dockerfile): uvicorn
lets in-flight requests run that long after SIGTERM, then cancels them. The
lifespan shutdown waits for the cancelled requests, so upload_blob's cleanup
deletes the half-written staging file before the process exits (uvicorn re-raises
SIGTERM right after the lifespan shutdown; docs/OPERATIONS.md, "Drain"). This test
starts the REAL app with the uvicorn CLI, as the image's CMD does, against the
Postgres/Redis test containers.
"""

from __future__ import annotations

import os
import pathlib
import signal
import socket
import subprocess  # nosec B404  # test harness: fixed argv lists, no shell
import sys
import time
import uuid
from collections.abc import Callable
from urllib.parse import quote

import httpx
import pytest
import redis

from app.config import settings
from app.jobs.routes import _ISSUED_PREFIX
from tests.conftest import CSRF_COOKIE, ORIGIN

_BACKEND = pathlib.Path(__file__).resolve().parents[1]
_GRACE = 2  # seconds; the image uses 60


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Api:
    def __init__(self, upload_dir: pathlib.Path, log_path: pathlib.Path) -> None:
        self.port = _free_port()
        self.upload_dir = upload_dir
        self.log_path = log_path
        self._log = log_path.open("wb")
        self.proc = subprocess.Popen(  # nosec B603  # test: uvicorn via sys.executable, fixed argv
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
            ],
            cwd=_BACKEND,
            # Inherits the test containers' settings from conftest.
            env={
                **os.environ,
                "STORAGE_PROXY_MODE": "true",
                "UPLOAD_TMPDIR": str(upload_dir),
                "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN": str(_GRACE),
            },
            stdout=self._log,
            stderr=subprocess.STDOUT,
        )

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def log(self) -> str:
        return self.log_path.read_text(errors="replace")[-4000:]

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=10)
        self._log.close()


@pytest.fixture
def api(tmp_path):
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    server = _Api(upload_dir, tmp_path / "uvicorn.log")
    yield server
    server.stop()


def _wait(predicate: Callable[[], bool], what: str, api: _Api, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.1)
    pytest.fail(f"timed out waiting for {what}\n--- uvicorn log ---\n{api.log()}")


def _healthy(api: _Api) -> bool:
    try:
        return httpx.get(f"{api.base_url}/api/healthz", timeout=1).status_code == 200
    except httpx.TransportError:
        return False


def test_sigterm_cancels_a_stalled_proxy_upload_and_deletes_its_file(api, create_user):
    _wait(lambda: _healthy(api), "uvicorn to serve /api/healthz", api)
    user = create_user()
    with httpx.Client(base_url=api.base_url) as client:
        r = client.post(
            "/api/auth/login",
            json={"email": user.email, "password": user.password},
            headers={"Origin": ORIGIN},
        )
        assert r.status_code == 200, r.text
        cookies = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
        csrf = client.cookies[CSRF_COOKIE]

    # create_upload would also create the MinIO buckets; issue the key directly.
    key = f"uploads/{user.id}/{uuid.uuid4()}/source.wav"
    with redis.Redis.from_url(settings.redis_url(settings.redis_db_ratelimit)) as issued:
        issued.set(f"{_ISSUED_PREFIX}{key}", "1")

    # A client that stalls after the first 64 KiB of an announced 1 MiB body.
    sent = b"\0" * 65536
    head = (
        f"PUT /api/uploads/blob?key={quote(key)} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{api.port}\r\n"
        f"Origin: {ORIGIN}\r\n"
        f"X-CSRF-Token: {csrf}\r\n"
        f"Cookie: {cookies}\r\n"
        "Content-Type: application/octet-stream\r\n"
        f"Content-Length: {1024 * 1024}\r\n\r\n"
    )
    with socket.create_connection(("127.0.0.1", api.port)) as upload:
        upload.sendall(head.encode() + sent)

        def _staged() -> bool:
            files = list(api.upload_dir.iterdir())
            return len(files) == 1 and files[0].stat().st_size == len(sent)

        _wait(_staged, "upload_blob to stage the received part", api)

        # docker stop -> init -> SIGTERM to uvicorn.
        stopped_at = time.monotonic()
        api.proc.send_signal(signal.SIGTERM)
        try:
            api.proc.wait(timeout=_GRACE + 15)
        except subprocess.TimeoutExpired:
            pytest.fail(f"uvicorn did not cancel the upload\n--- uvicorn log ---\n{api.log()}")
        elapsed = time.monotonic() - stopped_at

    # The request got the graceful period, then was cancelled and cleaned up.
    assert elapsed >= _GRACE - 0.5, (elapsed, api.log())
    assert "timeout graceful shutdown exceeded" in api.log()
    assert list(api.upload_dir.iterdir()) == [], api.log()
