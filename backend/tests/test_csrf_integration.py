"""CSRF double-submit + Origin allowlist exercised end-to-end over the ASGI app."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.asyncio

ORIGIN = "http://testserver"


async def test_mutating_request_without_csrf_header_403(client, create_user, login):
    user = create_user()
    await login(client, user)
    # POST /api/uploads is CSRF-protected; omit the X-CSRF-Token header.
    r = await client.post(
        "/api/uploads",
        json={"filename": "audio.wav"},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "CSRF-Prüfung fehlgeschlagen"


async def test_mutating_request_wrong_origin_403(client, create_user, login, csrf_headers):
    user = create_user()
    await login(client, user)
    r = await client.post(
        "/api/uploads",
        json={"filename": "audio.wav"},
        headers=csrf_headers(client, origin="http://evil.example"),
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "CSRF-Prüfung fehlgeschlagen"


async def test_mutating_request_correct_token_and_origin_allowed(
    client, create_user, login, csrf_headers
):
    user = create_user()
    await login(client, user)
    r = await client.post(
        "/api/uploads",
        json={"filename": "audio.wav"},
        headers=csrf_headers(client),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["object_key"].startswith(f"uploads/{user.id}/")
    assert body["proxy"] is False


async def test_wrong_csrf_token_value_403(client, create_user, login):
    user = create_user()
    await login(client, user)
    r = await client.post(
        "/api/uploads",
        json={"filename": "audio.wav"},
        headers={"Origin": ORIGIN, "X-CSRF-Token": "forged-token-value"},
    )
    assert r.status_code == 403


async def test_non_ascii_csrf_header_403_not_500(client, create_user, login):
    user = create_user()
    await login(client, user)
    r = await client.post(
        "/api/uploads",
        json={"filename": "audio.wav"},
        # httpx sends bytes verbatim (str values must be ASCII); Starlette decodes latin-1.
        headers={"Origin": ORIGIN, "X-CSRF-Token": "tök".encode("latin-1")},
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "CSRF-Prüfung fehlgeschlagen"
