"""Admin API GET /api/admin/system: the running version and build for admins only,
the releases link in every mode, and the update check only when switched on (off:
not a single outbound request)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from app.admin import update_check
from app.config import settings
from app.models import AppRole
from app.version import REVISION, VERSION

pytestmark = pytest.mark.asyncio

URL = "/api/admin/system"


@pytest.fixture(autouse=True)
def _fresh_cache():
    update_check.reset()
    yield
    update_check.reset()


@pytest.fixture
def github(monkeypatch):
    """api.github.com as a MockTransport; records the requests the API sends."""
    requests: list[httpx.Request] = []
    answer = {"status": 200, "json": [{"name": "v0.0.1"}]}

    async def body(data: bytes):
        # Streamed like a real connection: update_check reads the raw bytes.
        yield data

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(answer["status"], content=body(json.dumps(answer["json"]).encode()))

    def _async_client(**kwargs) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(update_check, "httpx", SimpleNamespace(AsyncClient=_async_client))
    return SimpleNamespace(requests=requests, answer=answer)


async def _as_admin(client, create_user, login) -> None:
    assert (await login(client, create_user(role=AppRole.admin))).status_code == 200


async def test_requires_login(client):
    assert (await client.get(URL)).status_code == 401


async def test_non_admins_get_403(client, create_user, login):
    await login(client, create_user())
    r = await client.get(URL)
    assert r.status_code == 403
    assert "version" not in r.text


async def test_admins_see_version_build_and_releases_link(client, create_user, login, monkeypatch):
    # Recorded, not only raised: the lookup turns any exception into state "error".
    clients: list[dict] = []
    lookups: list[str] = []

    def no_network(**kwargs):
        clients.append(kwargs)
        raise AssertionError("UPDATE_CHECK=false must not open any connection")

    async def no_lookup(repo: str):
        lookups.append(repo)
        raise AssertionError("UPDATE_CHECK=false must not look anything up")

    monkeypatch.setattr(update_check, "httpx", SimpleNamespace(AsyncClient=no_network))
    monkeypatch.setattr(update_check, "latest_release", no_lookup)
    await _as_admin(client, create_user, login)
    r = await client.get(URL)
    assert (clients, lookups) == ([], [])
    assert r.status_code == 200, r.text
    assert r.json() == {
        "version": VERSION,
        "revision": REVISION,  # None in a git checkout (the placeholder)
        "releases_url": "https://github.com/nilsmodel/skriptor/releases",
        "update_check": False,
        "update": None,
    }


async def test_a_release_archive_reports_its_commit(client, create_user, login, monkeypatch):
    from app.admin import system_routes

    sha = "0123456789abcdef0123456789abcdef01234567"
    monkeypatch.setattr(system_routes, "REVISION", sha)
    await _as_admin(client, create_user, login)
    assert (await client.get(URL)).json()["revision"] == sha


async def test_update_check_on_reports_a_newer_release(
    client, create_user, login, monkeypatch, github
):
    monkeypatch.setattr(settings, "update_check", True)
    monkeypatch.setattr(settings, "update_check_repo", "example-org/skriptor")
    major, minor, _patch = (int(p) for p in VERSION.split("."))
    newer = f"v{major}.{minor + 1}.0"
    github.answer["json"] = [{"name": f"v{VERSION}"}, {"name": newer}, {"name": "v99.0.0-rc1"}]
    await _as_admin(client, create_user, login)

    body = (await client.get(URL)).json()
    assert body["update_check"] is True
    assert body["releases_url"] == "https://github.com/example-org/skriptor/releases"
    update = body["update"]
    assert update["state"] == "available"
    assert update["latest"] == newer
    assert update["release_url"] == f"https://github.com/example-org/skriptor/releases/tag/{newer}"
    assert update["checked_at"].endswith(("Z", "+00:00"))
    (request,) = github.requests
    assert request.url.host == "api.github.com"
    assert request.url.path == "/repos/example-org/skriptor/tags"
    # No cookie, session or CSRF token of the admin's request goes along.
    assert "cookie" not in request.headers and "authorization" not in request.headers

    # A second visit within the day is answered from the cache.
    assert (await client.get(URL)).json()["update"] == update
    assert len(github.requests) == 1


async def test_update_check_failure_still_answers(client, create_user, login, monkeypatch, github):
    monkeypatch.setattr(settings, "update_check", True)
    github.answer.update(status=503, json={"message": "unavailable"})
    await _as_admin(client, create_user, login)
    r = await client.get(URL)
    assert r.status_code == 200
    update = r.json()["update"]
    assert (update["state"], update["latest"], update["release_url"]) == ("error", None, None)
    assert r.json()["releases_url"] == "https://github.com/nilsmodel/skriptor/releases"
