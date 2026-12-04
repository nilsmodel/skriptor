"""Log policy: one structured format for library and app lines (API and worker),
Caddy logs without query strings, headers or full client IPs, and the Redis
password kept out of the healthcheck's argv."""

from __future__ import annotations

import json
import logging
import pathlib
import re
import sys

import pytest
import structlog

from app.config import settings
from app.logging_config import configure_logging

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]
_LOGGERS = ("", "uvicorn", "uvicorn.error", "uvicorn.access", "httpx")


@pytest.fixture
def prod_logging(monkeypatch):
    """JSON renderer; restores the stdlib logger state and structlog defaults afterwards."""
    saved = {}
    for name in _LOGGERS:
        lg = logging.getLogger(name)
        saved[name] = (lg.level, lg.handlers[:], lg.propagate, lg.disabled)
    monkeypatch.setattr(settings, "environment", "prod")
    yield
    for name, (level, handlers, propagate, disabled) in saved.items():
        lg = logging.getLogger(name)
        lg.setLevel(level)
        lg.handlers[:] = handlers
        lg.propagate = propagate
        lg.disabled = disabled
    # configure_logging() caches loggers on first use; later tests get the defaults back.
    structlog.reset_defaults()


def _json_lines(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _uvicorn_logging() -> None:
    """The logger state uvicorn's LOGGING_CONFIG leaves before the app starts."""
    for name, stream in (("uvicorn", sys.stderr), ("uvicorn.access", sys.stdout)):
        lg = logging.getLogger(name)
        lg.handlers[:] = [logging.StreamHandler(stream)]
        lg.propagate = False
    logging.getLogger("uvicorn.error").setLevel(logging.INFO)


def test_library_records_become_json_lines(prod_logging, capsys):
    _uvicorn_logging()
    configure_logging()
    configure_logging()  # idempotent: still one line per record
    logging.getLogger("uvicorn.error").info("Uvicorn running on %s", "http://0.0.0.0:8000")
    logging.getLogger("sqlalchemy.pool").warning("pool overflow")
    structlog.get_logger().info("startup", environment="prod")

    out, err = capsys.readouterr()
    assert err == ""  # uvicorn's own plain-text handler no longer writes
    uv, sa, app = _json_lines(out)
    assert (uv["logger"], uv["level"], uv["event"]) == (
        "uvicorn.error",
        "info",
        "Uvicorn running on http://0.0.0.0:8000",
    )
    assert "timestamp" in uv
    assert (sa["logger"], sa["level"]) == ("sqlalchemy.pool", "warning")
    assert (app["event"], app["environment"]) == ("startup", "prod")


def test_library_exceptions_keep_the_traceback(prod_logging, capsys):
    configure_logging()
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        logging.getLogger("celery.app.trace").exception("Task transcribe raised")
    [rec] = _json_lines(capsys.readouterr().out)
    assert rec["level"] == "error"
    assert "RuntimeError: boom" in rec["exception"]


def test_uvicorn_access_log_stays_off(prod_logging, capsys):
    # Routing uvicorn's loggers through the root handler must not revive the access
    # log (client IP, URL with query): app/request_log.py writes the request line.
    _uvicorn_logging()
    access = logging.getLogger("uvicorn.access")
    configure_logging()
    configure_logging()
    assert access.disabled and not access.handlers and access.propagate is False
    access.info('172.18.0.1:5000 - "GET /api/jobs?key=uploads/u/x HTTP/1.1" 200')
    assert capsys.readouterr() == ("", "")


def test_httpx_request_urls_are_not_logged(prod_logging, capsys):
    configure_logging()
    httpx_log = logging.getLogger("httpx")
    httpx_log.info('HTTP Request: GET https://api.pwnedpasswords.com/range/ABCDE "HTTP/1.1 200 OK"')
    httpx_log.warning("retrying")
    assert [r["event"] for r in _json_lines(capsys.readouterr().out)] == ["retrying"]


def test_worker_uses_the_app_log_format(prod_logging, capsys, monkeypatch):
    from celery.app.log import Logging

    from app.transcription.celery_app import celery_app

    # celery's setup() writes these for its pool processes; restored after the test.
    for var in ("CELERY_LOG_LEVEL", "CELERY_LOG_FILE"):
        monkeypatch.setenv(var, "")
    for var in ("_MP_FORK_LOGLEVEL_", "_MP_FORK_LOGFILE_", "_MP_FORK_LOGFORMAT_"):
        monkeypatch.setenv(var, "")
    stdout = sys.stdout
    try:
        # What `celery worker` runs at startup (stdout redirection is on by default).
        handled = celery_app.log.setup(logging.INFO, None, redirect_stdouts=True)
    finally:
        Logging._setup = False
        logging.captureWarnings(False)
    assert handled  # our receiver configured logging, so Celery added no handler ...
    assert sys.stdout is stdout  # ... and app lines are not wrapped into WARNING records

    logging.getLogger("celery.worker.consumer").info("celery@host ready.")
    structlog.get_logger().info("job_started", job_id="j1")
    worker, app = _json_lines(capsys.readouterr().out)
    assert (worker["logger"], worker["event"]) == ("celery.worker.consumer", "celery@host ready.")
    assert (app["event"], app["level"]) == ("job_started", "info")


_CADDY_FILTER = {
    'request>uri regexp "[?].*" "?REDACTED"',
    "request>headers delete",
    "request>remote_port delete",
    "resp_headers delete",
    "request>remote_ip ip_mask {$CADDY_LOG_IPV4_PREFIX:24} {$CADDY_LOG_IPV6_PREFIX:48}",
    "request>client_ip ip_mask {$CADDY_LOG_IPV4_PREFIX:24} {$CADDY_LOG_IPV6_PREFIX:48}",
}


@pytest.mark.parametrize("name", ["Caddyfile", "Caddyfile.subpath"])
def test_caddy_logs_are_filtered_and_every_site_logs_access(name):
    # Behaviour (redaction in access and error lines) is checked against a real Caddy
    # by scripts/test-caddy-log-redaction.sh; this guards the config in both files.
    text = (REPO / "caddy" / name).read_text()
    glob = re.match(r"(?:#[^\n]*\n|\n)*(\{\n.*?\n\}\n)", text, re.S)
    assert glob, f"{name}: global options block not found"
    fields = re.search(
        r"^\tlog default \{\n\t\tformat filter \{\n\t\t\twrap json\n\t\t\tfields \{\n(.*?)\n\t\t\t\}",
        glob.group(1),
        re.M | re.S,
    )
    assert fields, f"{name}: no filtered `log default` in the global options"
    assert {line.strip() for line in fields.group(1).splitlines()} == _CADDY_FILTER
    sites = re.findall(r"^https://\S+ \{\n(.*?)^\}", text, re.M | re.S)
    assert sites and all(re.search(r"^\tlog$", site, re.M) for site in sites), name


def test_redis_healthcheck_keeps_the_password_out_of_argv():
    compose = (REPO / "docker-compose.yml").read_text()
    assert not re.search(r"redis-cli[^\n]*\s-a\s", compose)
    assert 'REDISCLI_AUTH=\\"$$(cat /run/secrets/redis_password)\\" redis-cli ping' in compose
