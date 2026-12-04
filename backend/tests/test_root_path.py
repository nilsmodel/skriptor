"""Subpath deployments: the app knows its external prefix (BASE_PATH) only as the ASGI
root_path, set by app/root_path.py instead of FastAPI's deprecated root_path argument."""

from __future__ import annotations

import warnings

import pytest
from fastapi import Request
from fastapi.exceptions import FastAPIDeprecationWarning
from httpx import ASGITransport, AsyncClient

from app.config import settings

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.mark.parametrize("base_path", ["", "/whisperx"])
async def test_base_path_becomes_the_root_path_without_a_deprecation(monkeypatch, base_path):
    from app.main import create_app

    monkeypatch.setattr(settings, "base_path", base_path)
    monkeypatch.setattr(settings, "environment", "dev")  # keeps the OpenAPI route
    with warnings.catch_warnings():
        warnings.simplefilter("error", FastAPIDeprecationWarning)
        app = create_app()

    @app.get("/api/_test/url")
    async def url(request: Request) -> dict[str, str]:
        return {
            "base_url": str(request.base_url),
            "url_for": str(request.url_for("url")),
            "path": request.scope["path"],
        }

    # Caddy's handle_path has already stripped the prefix: the path arrives without it.
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
        seen = (await c.get("/api/_test/url")).json()
        servers = (await c.get("/api/openapi.json")).json().get("servers")
        docs = (await c.get("/api/docs")).text

    assert seen == {
        "base_url": f"http://testserver{base_path}/",
        "url_for": f"http://testserver{base_path}/api/_test/url",
        "path": "/api/_test/url",
    }
    assert servers == ([{"url": base_path}] if base_path else None)
    assert f"'{base_path}/api/openapi.json'" in docs
