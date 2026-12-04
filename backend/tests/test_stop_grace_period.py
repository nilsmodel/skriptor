"""Deploys must not SIGKILL running work after Docker's default 10 s.

docker-compose.yml gives the workers time for Celery's warm shutdown and the api
more time than uvicorn's graceful-shutdown timeout (docs/OPERATIONS.md, "Drain").
"""

from __future__ import annotations

import pathlib
import re

import pytest
import yaml
from uvicorn.main import main as uvicorn_cli

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]
_SERVICES = yaml.safe_load((REPO / "docker-compose.yml").read_text())["services"]
_UNIT_SECONDS = {"h": 3600, "m": 60, "s": 1, "ms": 0.001}


def _default(value: str) -> str:
    """``${VAR:-30m}`` -> ``30m``; a literal passes through."""
    m = re.fullmatch(r"\$\{\w+:-([^}]+)\}", value)
    return m.group(1) if m else value


def _seconds(duration: str) -> float:
    """Compose duration (``75s``, ``1m30s``, ``1h``) in seconds."""
    parts = re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", duration)
    assert parts and "".join(n + u for n, u in parts) == duration, duration
    return sum(float(n) * _UNIT_SECONDS[u] for n, u in parts)


def _uvicorn_timeout() -> tuple[str, str]:
    """(name, value) of the graceful-shutdown ENV in the api stage of backend/Dockerfile."""
    dockerfile = (REPO / "backend" / "Dockerfile").read_text()
    api_stage = dockerfile.split(" AS api\n", 1)[1].split("\nFROM ", 1)[0]
    m = re.search(r"^ENV (UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN)=(\d+)$", api_stage, re.M)
    assert m, "api stage sets no UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN"
    return m.group(1), m.group(2)


@pytest.mark.parametrize("service", ["worker", "worker-gpu"])
def test_workers_get_time_to_finish_the_running_job(service):
    value = _SERVICES[service]["stop_grace_period"]
    assert value.startswith("${WORKER_STOP_GRACE_PERIOD:-"), value
    assert _seconds(_default(value)) >= 600


@pytest.mark.parametrize("template", [".env.example", ".env.subpath.example"])
def test_env_templates_carry_the_compose_default(template):
    m = re.search(r"^WORKER_STOP_GRACE_PERIOD=(\S+)$", (REPO / template).read_text(), re.M)
    assert m, f"{template} lacks WORKER_STOP_GRACE_PERIOD"
    assert m.group(1) == _default(_SERVICES["worker"]["stop_grace_period"])


def test_api_outlasts_uvicorns_graceful_shutdown():
    # uvicorn cancels in-flight requests after its timeout; their cleanup (deleting a
    # partial proxy upload, awaited in the lifespan shutdown) must finish before
    # Docker's SIGKILL, with a few seconds left for the rest of the shutdown.
    from app.main import _CANCELLED_REQUEST_CLEANUP_SECONDS

    _, timeout = _uvicorn_timeout()
    grace = _seconds(_default(_SERVICES["api"]["stop_grace_period"]))
    assert grace >= int(timeout) + _CANCELLED_REQUEST_CLEANUP_SECONDS + 5


def test_uvicorn_reads_the_timeout_from_the_image_environment(monkeypatch):
    # The CMD passes no --timeout-graceful-shutdown, so the ENV must be the name
    # uvicorn's CLI derives for that option.
    name, value = _uvicorn_timeout()
    monkeypatch.setenv(name, value)
    ctx = uvicorn_cli.make_context("uvicorn", ["app.main:app"])
    assert ctx.params["timeout_graceful_shutdown"] == int(value)
