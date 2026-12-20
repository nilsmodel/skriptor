"""Whether a newer Skriptor release exists (UPDATE_CHECK=true only).

Privacy first: nothing runs unless the operator switches it on, and then only
lazily, when an admin opens the admin area (GET /api/admin/system). No background
polling, so no traffic while nobody looks; the result is kept in this process for
a day (an hour after a failure). The request to api.github.com carries no
credentials, no cookies and nothing about the installation or its version; GitHub
sees the server's IP address. Of the answer only tag names are used, and only
those that are plain release versions: every URL shown is built here from the
configured repository and such a tag, never taken from the response.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import httpx
from pydantic import BaseModel

from app.logging_config import get_logger
from app.version import VERSION

log = get_logger(__name__)

# One page of up to 100 tags (per_page=100): far more than this project has.
_TAGS_URL = "https://api.github.com/repos/{repo}/tags"
_HEADERS = {
    "Accept": "application/vnd.github+json",
    # Uncompressed only: the size cap counts the bytes received, and a small
    # compressed answer cannot unpack into far more behind its back.
    "Accept-Encoding": "identity",
    # GitHub refuses requests without one; generic on purpose (no version, no host).
    "User-Agent": "Skriptor-update-check",
}
_TIMEOUT_SECONDS = 5
_MAX_BODY_BYTES = 1024 * 1024
_SUCCESS_TTL_SECONDS = 24 * 3600
_FAILURE_TTL_SECONDS = 3600
# Releases only ("0.4.0", "v0.4.0"): pre-releases ("v0.4.0-rc1") and anything else
# are skipped. ASCII digits, bounded: a tag goes into a URL as it is.
_RELEASE_TAG = re.compile(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})", re.ASCII)

UpdateState = Literal["current", "available", "error"]


class UpdateStatus(BaseModel):
    # current: no newer release; available: `latest` is newer; error: lookup failed.
    state: UpdateState
    latest: str | None  # the newest release tag (None: none found, or error)
    checked_at: datetime  # UTC
    release_url: str | None  # that tag's page on github.com


class UpdateCheckError(Exception):
    """The lookup failed; the message is short and never holds the response body."""


@dataclass(frozen=True)
class _Cached:
    repo: str
    expires: float  # time.monotonic()
    status: UpdateStatus


@dataclass
class _State:
    cache: _Cached | None = None
    # One lookup at a time: admins opening the page together share its result.
    lock: asyncio.Lock | None = None


_state = _State()


def reset() -> None:
    """Forget the cached result (tests; each of them runs its own event loop)."""
    _state.cache = None
    _state.lock = None


def release_version(tag: str) -> tuple[int, int, int] | None:
    """The version of a plain release tag, None for anything else."""
    m = _RELEASE_TAG.fullmatch(tag)
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


# tests/test_version.py keeps VERSION a plain release version.
_RUNNING = release_version(VERSION) or (0, 0, 0)


async def _fetch_tag_names(repo: str) -> list[str]:
    # A fresh client per lookup: no cookie jar survives, and no auth is configured.
    async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS, follow_redirects=False) as client:
        async with client.stream(
            "GET", _TAGS_URL.format(repo=repo), params={"per_page": "100"}, headers=_HEADERS
        ) as resp:
            if resp.status_code != 200:
                raise UpdateCheckError(f"HTTP {resp.status_code}")
            # httpx unpacks any Content-Encoding an answer declares, asked for or not
            # (stacked too); refused here and read raw, so the cap holds in memory.
            if resp.headers.get("Content-Encoding", "identity").strip().lower() != "identity":
                raise UpdateCheckError("unexpected encoding")
            body = bytearray()
            async for chunk in resp.aiter_raw():
                body += chunk
                if len(body) > _MAX_BODY_BYTES:
                    raise UpdateCheckError("response too large")
    try:
        data = json.loads(body)
    except ValueError:
        raise UpdateCheckError("malformed JSON") from None
    if not isinstance(data, list):
        raise UpdateCheckError("unexpected JSON")
    return [t["name"] for t in data if isinstance(t, dict) and isinstance(t.get("name"), str)]


async def _lookup(repo: str) -> tuple[UpdateStatus, int]:
    checked_at = datetime.now(UTC)
    try:
        # httpx's timeout applies to each connect and read; this bounds the whole
        # lookup, so a slow answer cannot hold the page (and the lock) for longer.
        async with asyncio.timeout(_TIMEOUT_SECONDS):
            names = await _fetch_tag_names(repo)
    except Exception as exc:  # noqa: BLE001 — the admin page must not fail with the lookup
        # Our own short reason or the exception's type only: no response body in the log.
        reason = str(exc) if isinstance(exc, UpdateCheckError) else type(exc).__name__
        log.warning("update_check_failed", repo=repo, reason=reason)
        status = UpdateStatus(state="error", latest=None, checked_at=checked_at, release_url=None)
        return status, _FAILURE_TTL_SECONDS
    releases = [(v, name) for name in names if (v := release_version(name)) is not None]
    if not releases:
        status = UpdateStatus(state="current", latest=None, checked_at=checked_at, release_url=None)
        return status, _SUCCESS_TTL_SECONDS
    newest, tag = max(releases)
    status = UpdateStatus(
        state="available" if newest > _RUNNING else "current",
        latest=tag,
        checked_at=checked_at,
        # The validated tag only; GitHub shows a tag's page even without a release.
        release_url=f"https://github.com/{repo}/releases/tag/{tag}",
    )
    return status, _SUCCESS_TTL_SECONDS


def _fresh(repo: str) -> UpdateStatus | None:
    cached = _state.cache
    if cached is not None and cached.repo == repo and cached.expires > time.monotonic():
        return cached.status
    return None


async def latest_release(repo: str) -> UpdateStatus:
    """The newest release of ``repo`` compared with VERSION, cached in-process."""
    if (status := _fresh(repo)) is not None:
        return status
    if _state.lock is None:
        _state.lock = asyncio.Lock()
    async with _state.lock:
        # A request that waited here gets the result of the lookup it waited for.
        if (status := _fresh(repo)) is not None:
            return status
        status, ttl = await _lookup(repo)
        _state.cache = _Cached(repo=repo, expires=time.monotonic() + ttl, status=status)
        return status
