"""Structured (JSON) logging via structlog.

Emits one JSON object per line — friendly to `docker logs` + log shippers.
Never log secrets, passwords, session ids, CSRF tokens or TOTP codes, and no
personal data that the log does not need: container logs are kept outside the
retention periods (size-rotated). E-mail addresses at most as their reference
(app/security/pseudonym.py), no client IPs (the audit log keeps those), no
filenames or object keys.
"""

from __future__ import annotations

import logging
import sys

import structlog

from app.config import settings


def configure_logging() -> None:
    level = getattr(logging, settings.log_level.upper(), logging.INFO)

    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level)
    mute_access_log()

    shared_processors = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    if settings.is_prod:
        renderer = structlog.processors.JSONRenderer()
    else:
        # Slightly more readable in a dev terminal, still structured.
        renderer = structlog.dev.ConsoleRenderer(colors=False)

    structlog.configure(
        processors=[*shared_processors, renderer],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def mute_access_log() -> None:
    """Switch off uvicorn's access log (client IP plus the full URL with its query
    string) also when the server was started without ``--no-access-log``; the API
    writes its own line without personal data (app/request_log.py)."""
    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.propagate = False
    access.disabled = True


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
