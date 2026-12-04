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

# Name of the root handler installed below (lets a second call replace it).
_HANDLER_NAME = "skriptor"


def configure_logging() -> None:
    level = getattr(logging, settings.log_level.upper(), logging.INFO)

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

    # Stdlib loggers (uvicorn, httpx, SQLAlchemy, Celery, ML libraries) go through the
    # same processors and renderer, so a container writes one format (JSON in prod).
    handler = logging.StreamHandler(sys.stdout)
    handler.set_name(_HANDLER_NAME)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=[structlog.stdlib.add_logger_name, *shared_processors],
            processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, renderer],
        )
    )
    root = logging.getLogger()
    for old in [h for h in root.handlers if h.get_name() == _HANDLER_NAME]:
        root.removeHandler(old)  # idempotent: one line per record
    root.addHandler(handler)
    root.setLevel(level)

    # uvicorn's server/error logger ships its own plain-text handler: route it via root.
    # "uvicorn.access" stays muted (mute_access_log above; app/request_log.py logs instead).
    uvicorn_logger = logging.getLogger("uvicorn")
    uvicorn_logger.handlers.clear()
    uvicorn_logger.propagate = True
    # httpx logs every outgoing request URL at INFO (OIDC/JWKS endpoints, the HIBP
    # range prefix of a password hash): keep only its warnings.
    logging.getLogger("httpx").setLevel(max(level, logging.WARNING))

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
