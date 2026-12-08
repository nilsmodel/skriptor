"""Have-I-Been-Pwned range check (app/security/hibp.py): only the 5-character
SHA-1 prefix goes out, the suffix is matched locally, and errors fail open."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.security import hibp

pytestmark = pytest.mark.unit

# SHA-1("password") = 5BAA61E4C9B93F3F0682250B6CF8331B7EE68FD8 (the protocol's key:
# a different hash, e.g. SHA-256, would never match and fail open silently).
PREFIX, SUFFIX = "5BAA6", "1E4C9B93F3F0682250B6CF8331B7EE68FD8"


def _range_api(monkeypatch, *, status: int = 200, body: str = "", error: Exception | None = None):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if error is not None:
            raise error
        return httpx.Response(status, text=body)

    def _async_client(**kwargs) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(hibp, "httpx", SimpleNamespace(AsyncClient=_async_client))
    return requests


@pytest.mark.asyncio
async def test_listed_password_is_found_by_its_suffix(monkeypatch):
    requests = _range_api(
        monkeypatch, body=f"0018A45C4D1DEF81644B54AB7F969B88D65:1\r\n{SUFFIX.lower()}:3\r\n"
    )
    assert await hibp.is_password_pwned("password") is True
    (request,) = requests
    assert request.url.path == f"/range/{PREFIX}"  # only the prefix leaves the process
    assert SUFFIX not in str(request.url)
    assert request.headers["Add-Padding"] == "true"


@pytest.mark.asyncio
async def test_unlisted_password_is_not_pwned(monkeypatch):
    _range_api(monkeypatch, body="0018A45C4D1DEF81644B54AB7F969B88D65:1\r\n")
    assert await hibp.is_password_pwned("password") is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "api", [{"status": 503}, {"error": httpx.ConnectError("no route to host")}]
)
async def test_api_errors_fail_open(monkeypatch, api):
    _range_api(monkeypatch, body=f"{SUFFIX}:3\r\n", **api)
    assert await hibp.is_password_pwned("password") is False
