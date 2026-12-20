"""The optional update check (app/admin/update_check.py): one plain GET to GitHub's
tags API without credentials or instance data, only plain release tags count,
every URL is built from the validated tag, failures never break the admin page,
and the result is cached (a day, an hour after a failure) behind one lookup."""

from __future__ import annotations

import asyncio
import gzip
import json
from types import SimpleNamespace

import httpx
import pytest

from app.admin import update_check
from tests.log_recorder import record_log

pytestmark = pytest.mark.unit

REPO = "example-org/skriptor"


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    update_check.reset()
    # A fixed running version, so the cases do not move with each release.
    monkeypatch.setattr(update_check, "_RUNNING", (1, 4, 2))
    yield
    update_check.reset()


def _tags(*names: str) -> list[dict]:
    # The shape of GitHub's answer, with URLs that must never be passed on.
    return [
        {
            "name": n,
            "zipball_url": f"https://evil.example/{n}.zip",
            "commit": {"sha": "0" * 40, "url": "https://evil.example/commit"},
        }
        for n in names
    ]


async def _wire(body: bytes):
    # Streamed in network-sized chunks, as a real connection delivers it (a bytes
    # body would be read, and decoded, when the Response is built).
    for i in range(0, len(body), 64 * 1024):
        yield body[i : i + 64 * 1024]


class _GitHub:
    """A MockTransport stand-in for api.github.com that records every request."""

    def __init__(self, monkeypatch, *, status=200, body=None, headers=None, error=None, delay=0.0):
        self.requests: list[httpx.Request] = []
        self.status, self.headers, self.error, self.delay = status, headers, error, delay
        self.body = body if isinstance(body, bytes) else json.dumps(body or []).encode()
        self.client_kwargs: list[dict] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.error is not None:
                raise self.error
            return httpx.Response(self.status, headers=self.headers, content=_wire(self.body))

        def _async_client(**kwargs) -> httpx.AsyncClient:
            self.client_kwargs.append(kwargs)
            return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)

        monkeypatch.setattr(update_check, "httpx", SimpleNamespace(AsyncClient=_async_client))


# ---- The request --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_one_plain_get_without_credentials_or_instance_data(monkeypatch):
    gh = _GitHub(monkeypatch, body=_tags("v1.4.2"))
    await update_check.latest_release(REPO)
    (request,) = gh.requests
    assert request.method == "GET"
    assert str(request.url) == f"https://api.github.com/repos/{REPO}/tags?per_page=100"
    assert request.headers["Accept"] == "application/vnd.github+json"
    assert request.headers["Accept-Encoding"] == "identity"  # the size cap counts wire bytes
    assert request.headers["User-Agent"] == "Skriptor-update-check"  # no version, no host
    for header in ("Authorization", "Cookie", "Referer", "X-Forwarded-For"):
        assert header not in request.headers
    (kwargs,) = gh.client_kwargs
    assert kwargs == {"timeout": 5, "follow_redirects": False}


@pytest.mark.asyncio
async def test_a_redirect_is_not_followed(monkeypatch):
    # With a Location httpx would follow it if allowed; without one it never does.
    gh = _GitHub(monkeypatch, status=301, headers={"Location": "https://evil.example/tags"})
    log = record_log(monkeypatch, update_check)
    status = await update_check.latest_release(REPO)
    assert status.state == "error"
    assert [r.url.host for r in gh.requests] == ["api.github.com"]
    assert log.calls[0][2]["reason"] == "HTTP 301"


# ---- Comparing with the running version ---------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tags", "state", "latest"),
    [
        (["v1.4.1", "v1.5.0", "v1.4.2"], "available", "v1.5.0"),
        (["v1.4.10", "v1.4.9"], "available", "v1.4.10"),  # numerically, not by text
        (["2.0.0"], "available", "2.0.0"),  # without the "v" as well
        (["v1.4.2", "v1.4.1"], "current", "v1.4.2"),  # the running one
        (["v1.3.9", "v0.9.0"], "current", "v1.3.9"),  # older (a build ahead of its tags)
    ],
)
async def test_the_newest_release_tag_is_compared_numerically(monkeypatch, tags, state, latest):
    _GitHub(monkeypatch, body=_tags(*tags))
    status = await update_check.latest_release(REPO)
    assert (status.state, status.latest) == (state, latest)
    assert status.release_url == f"https://github.com/{REPO}/releases/tag/{latest}"
    assert status.checked_at.tzinfo is not None
    assert status.checked_at.utcoffset().total_seconds() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tags",
    [
        [],
        ["v9.0.0-rc1", "v9.0.0-beta.2", "v9.0.0rc3"],  # pre-releases are skipped
        ["latest", "release-9", "v9.0", "v9.0.0.1", "v12345.0.0", "v9.0.0 ", "V9.0.0"],
        ["v9.0.0/../../evil", "v9.0.0?x=1", "v9.0.0#x", "../v9.0.0", "v９.0.0"],
    ],
)
async def test_without_a_plain_release_tag_nothing_is_newer(monkeypatch, tags):
    _GitHub(monkeypatch, body=_tags(*tags))
    status = await update_check.latest_release(REPO)
    assert (status.state, status.latest, status.release_url) == ("current", None, None)


@pytest.mark.asyncio
async def test_entries_without_a_string_name_are_skipped(monkeypatch):
    body = [{"name": 7}, {"no_name": "v9.0.0"}, "v9.0.0", None, {"name": "v1.5.0"}]
    _GitHub(monkeypatch, body=body)
    status = await update_check.latest_release(REPO)
    assert (status.state, status.latest) == ("available", "v1.5.0")


@pytest.mark.asyncio
async def test_release_url_is_built_from_the_tag_never_from_the_response(monkeypatch):
    _GitHub(monkeypatch, body=_tags("v1.5.0"))
    status = await update_check.latest_release(REPO)
    assert status.release_url == f"https://github.com/{REPO}/releases/tag/v1.5.0"
    assert "evil" not in status.model_dump_json()


# ---- Failures -----------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("github", "reason"),
    [
        (
            {"status": 403, "body": b'{"message": "API rate limit exceeded SECRET-BODY"}'},
            "HTTP 403",
        ),
        ({"status": 404, "body": b"SECRET-BODY"}, "HTTP 404"),
        ({"status": 500, "body": b"SECRET-BODY"}, "HTTP 500"),
        ({"body": b"<html>SECRET-BODY</html>"}, "malformed JSON"),
        ({"body": b"\xff\xfeSECRET-BODY"}, "malformed JSON"),
        ({"body": b'{"message": "SECRET-BODY"}'}, "unexpected JSON"),
        # A compressed answer is refused, not unpacked: the size cap counts wire bytes.
        (
            {"body": gzip.compress(b"[]"), "headers": {"Content-Encoding": "gzip"}},
            "unexpected encoding",
        ),
        (
            {"body": b"[]", "headers": {"Content-Encoding": "gzip, gzip"}},
            "unexpected encoding",
        ),
        ({"body": b"[]", "headers": {"Content-Encoding": "br"}}, "unexpected encoding"),
        ({"error": httpx.ConnectTimeout("timed out")}, "ConnectTimeout"),
        ({"error": httpx.ReadTimeout("timed out")}, "ReadTimeout"),
        ({"error": httpx.ConnectError("SECRET-BODY")}, "ConnectError"),
    ],
)
async def test_failures_report_an_error_and_log_no_body(monkeypatch, github, reason):
    _GitHub(monkeypatch, **github)
    log = record_log(monkeypatch, update_check)
    status = await update_check.latest_release(REPO)
    assert (status.state, status.latest, status.release_url) == ("error", None, None)
    assert log.calls == [("warning", "update_check_failed", {"repo": REPO, "reason": reason})]
    assert "SECRET-BODY" not in repr(log.calls)


@pytest.mark.asyncio
async def test_the_whole_lookup_has_a_deadline(monkeypatch):
    # A slow answer (each read within httpx's timeout) still ends at the deadline.
    monkeypatch.setattr(update_check, "_TIMEOUT_SECONDS", 0.05)
    _GitHub(monkeypatch, body=_tags("v1.5.0"), delay=1.0)
    log = record_log(monkeypatch, update_check)
    status = await update_check.latest_release(REPO)
    assert status.state == "error"
    assert log.calls[0][2]["reason"] == "TimeoutError"


@pytest.mark.asyncio
async def test_a_body_over_one_mebibyte_is_cut_off(monkeypatch):
    big = json.dumps(_tags("v1.5.0") * 10000).encode()
    assert len(big) > update_check._MAX_BODY_BYTES
    _GitHub(monkeypatch, body=big)
    log = record_log(monkeypatch, update_check)
    status = await update_check.latest_release(REPO)
    assert status.state == "error"
    assert log.calls[0][2]["reason"] == "response too large"


@pytest.mark.asyncio
async def test_an_identity_encoding_is_read(monkeypatch):
    _GitHub(monkeypatch, body=_tags("v1.5.0"), headers={"Content-Encoding": "identity"})
    assert (await update_check.latest_release(REPO)).state == "available"


@pytest.mark.asyncio
async def test_an_unexpected_exception_still_answers(monkeypatch):
    _GitHub(monkeypatch, body=b"[" * 100_000)  # too deep for the JSON parser
    log = record_log(monkeypatch, update_check)
    status = await update_check.latest_release(REPO)
    assert status.state == "error"
    assert log.calls[0][2]["reason"] == "RecursionError"


# ---- Cache and lock -----------------------------------------------------------------
class _Clock:
    """The module's clock only (the event loop keeps the real one)."""

    def __init__(self, monkeypatch):
        self.now = 1000.0
        monkeypatch.setattr(update_check, "time", SimpleNamespace(monotonic=lambda: self.now))


@pytest.mark.asyncio
async def test_a_success_is_cached_for_a_day(monkeypatch):
    clock = _Clock(monkeypatch)
    gh = _GitHub(monkeypatch, body=_tags("v1.5.0"))
    first = await update_check.latest_release(REPO)
    clock.now += 24 * 3600 - 1
    assert await update_check.latest_release(REPO) == first
    assert len(gh.requests) == 1
    clock.now += 1
    await update_check.latest_release(REPO)
    assert len(gh.requests) == 2


@pytest.mark.asyncio
async def test_a_failure_is_cached_for_an_hour(monkeypatch):
    clock = _Clock(monkeypatch)
    gh = _GitHub(monkeypatch, status=503)
    assert (await update_check.latest_release(REPO)).state == "error"
    clock.now += 3600 - 1
    await update_check.latest_release(REPO)
    assert len(gh.requests) == 1
    clock.now += 1
    gh.status, gh.body = 200, json.dumps(_tags("v1.5.0")).encode()
    assert (await update_check.latest_release(REPO)).state == "available"
    assert len(gh.requests) == 2


@pytest.mark.asyncio
async def test_another_repository_is_not_answered_from_the_cache(monkeypatch):
    _Clock(monkeypatch)
    gh = _GitHub(monkeypatch, body=_tags("v1.5.0"))
    await update_check.latest_release(REPO)
    other = await update_check.latest_release("someone/fork")
    assert len(gh.requests) == 2
    assert other.release_url == "https://github.com/someone/fork/releases/tag/v1.5.0"


@pytest.mark.asyncio
async def test_parallel_requests_share_one_lookup(monkeypatch):
    gh = _GitHub(monkeypatch, body=_tags("v1.5.0"), delay=0.05)
    results = await asyncio.gather(*(update_check.latest_release(REPO) for _ in range(5)))
    assert len(gh.requests) == 1
    assert {r.latest for r in results} == {"v1.5.0"}


def test_release_version_parses_plain_release_tags_only():
    assert update_check.release_version("v0.3.0") == (0, 3, 0)
    assert update_check.release_version("10.20.30") == (10, 20, 30)
    assert update_check.release_version("v0.3.0\n") is None
    assert update_check.release_version("v0.3.0-rc1") is None
