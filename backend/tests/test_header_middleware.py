"""Security headers: the app's middleware (app/security/headers.py) and the edge
headers only Caddy sets (CSP, frame-ancestors)."""

from __future__ import annotations

import pathlib
import re

import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from httpx import ASGITransport, AsyncClient

from app.root_path import RootPathMiddleware
from app.security.headers import SecurityHeadersMiddleware

REPO = pathlib.Path(__file__).resolve().parents[2]
HARDENING = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "strict-origin-when-cross-origin",
}


def _mini(root_path: str = "") -> FastAPI:
    app = FastAPI()

    @app.get("/api/cached")
    async def cached():
        # A route that asks for caching and leaks its server software.
        return PlainTextResponse(
            "x", headers={"Cache-Control": "public, max-age=600", "Server": "uvicorn"}
        )

    @app.get("/api/strict")
    async def strict():
        return PlainTextResponse("x", headers={"Referrer-Policy": "no-referrer"})

    @app.get("/static/app.js")
    async def static():
        return PlainTextResponse("x", headers={"Cache-Control": "public, max-age=600"})

    app.add_middleware(SecurityHeadersMiddleware)
    if root_path:
        app.add_middleware(RootPathMiddleware, root_path=root_path)  # as app.main does
    return app


async def _get(app: FastAPI, path: str):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
        return await c.get(path)


# ---- Middleware ------------------------------------------------------------
@pytest.mark.unit
@pytest.mark.asyncio
# Subpath installs: Caddy's handle_path strips /whisperx, the app runs with root_path.
@pytest.mark.parametrize("root_path", ["", "/whisperx"])
async def test_api_responses_are_hardened_and_never_cached(root_path):
    r = await _get(_mini(root_path), "/api/cached")
    assert r.status_code == 200
    for name, value in HARDENING.items():
        assert r.headers[name] == value
    assert r.headers["cache-control"] == "no-store"  # overrides what the route asked for
    assert "server" not in r.headers


@pytest.mark.unit
@pytest.mark.asyncio
async def test_non_api_responses_keep_their_caching():
    r = await _get(_mini(), "/static/app.js")
    for name, value in HARDENING.items():
        assert r.headers[name] == value
    assert r.headers["cache-control"] == "public, max-age=600"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a_route_may_tighten_a_default():
    r = await _get(_mini(), "/api/strict")
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-frame-options"] == "DENY"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "status"),
    [("/api/healthz", 200), ("/api/auth/me", 401), ("/api/no-such-route", 404)],
)
async def test_the_app_sends_them_on_every_api_response(client, path, status):
    r = await client.get(path)
    assert r.status_code == status
    for name, value in HARDENING.items():
        assert r.headers[name] == value
    assert r.headers["cache-control"] == "no-store"
    assert "server" not in r.headers


# ---- Edge (Caddy) ------------------------------------------------------------
def _csp(caddyfile: str) -> dict[str, list[str]]:
    m = re.search(r'^\s*Content-Security-Policy "([^"]+)"$', caddyfile, re.M)
    assert m, "security_headers must set a Content-Security-Policy"
    directives = (d.split() for d in m.group(1).split(";") if d.strip())
    return {d[0]: d[1:] for d in directives}


@pytest.mark.unit
@pytest.mark.parametrize("name", ["Caddyfile", "Caddyfile.subpath"])
def test_caddy_sets_the_headers_the_app_leaves_to_the_edge(name):
    text = (REPO / "caddy" / name).read_text()
    snippet = text.split("(security_headers) {", 1)[1].split("\n}\n", 1)[0]
    # The site serving the SPA and the API imports the snippet.
    app_site = text.split("https://{$APP_HOSTNAME:app.localhost} {", 1)[1]
    assert "\n\timport security_headers\n" in app_site.split("\n}\n", 1)[0]

    csp = _csp(snippet)
    assert csp["frame-ancestors"] == ["'none'"]  # clickjacking
    assert csp["default-src"] == ["'self'"]
    assert csp["script-src"] == ["'self'"]  # no inline or eval'd script
    assert csp["object-src"] == ["'none'"]
    assert csp["base-uri"] == ["'self'"]
    assert csp["form-action"] == ["'self'"]
    assert 'X-Content-Type-Options "nosniff"' in snippet
    assert 'X-Frame-Options "DENY"' in snippet
    assert "-Server" in snippet.split()
