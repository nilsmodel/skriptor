"""Log format outside production: readable key=value lines without colour codes, for
app and library records alike; an unknown LOG_LEVEL falls back to INFO."""

from __future__ import annotations

import json
import logging

import pytest
import structlog

from app.config import settings
from app.logging_config import configure_logging

pytestmark = pytest.mark.unit

_LOGGERS = ("", "uvicorn", "uvicorn.access", "httpx")


@pytest.fixture
def restore_logging():
    """Restores the stdlib logger state and structlog's defaults afterwards."""
    saved = {}
    for name in _LOGGERS:
        lg = logging.getLogger(name)
        saved[name] = (lg.level, lg.handlers[:], lg.propagate, lg.disabled)
    yield
    for name, (level, handlers, propagate, disabled) in saved.items():
        lg = logging.getLogger(name)
        lg.setLevel(level)
        lg.handlers[:] = handlers
        lg.propagate = propagate
        lg.disabled = disabled
    structlog.reset_defaults()


def _is_json(line: str) -> bool:
    try:
        json.loads(line)
    except ValueError:
        return False
    return True


def test_dev_lines_are_readable_and_not_json(restore_logging, monkeypatch, capsys):
    monkeypatch.setattr(settings, "environment", "dev")
    configure_logging()
    structlog.get_logger().info("startup", environment="dev")
    logging.getLogger("sqlalchemy.pool").warning("pool overflow")

    out = capsys.readouterr().out
    app_line, library_line = out.splitlines()
    assert not _is_json(app_line) and not _is_json(library_line)
    assert "[info" in app_line and "startup" in app_line and "environment=dev" in app_line
    assert "[warning" in library_line and "pool overflow" in library_line
    assert "sqlalchemy.pool" in library_line
    assert "\x1b[" not in out  # no colour codes in container logs


def test_an_unknown_log_level_falls_back_to_info(restore_logging, monkeypatch, capsys):
    monkeypatch.setattr(settings, "log_level", "chatty")
    configure_logging()
    assert logging.getLogger().level == logging.INFO
    structlog.get_logger().debug("hidden")
    structlog.get_logger().info("shown")
    out = capsys.readouterr().out
    assert "shown" in out and "hidden" not in out
