"""422 through the real app: lone surrogates no longer turn into a 500, no input echoed."""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.asyncio

ORIGIN = "http://testserver"
JSON = {"Content-Type": "application/json"}


@pytest.mark.parametrize(
    "body",
    [
        b'{"email": "a@example.com", "password": "\\ud800"}',
        b'{"email": "\\ud800@example.com", "password": "x"}',
    ],
)
async def test_login_lone_surrogate_422(client, body):
    r = await client.post("/api/auth/login", content=body, headers={**JSON, "Origin": ORIGIN})
    assert r.status_code == 422, r.text
    assert all(set(e) == {"type", "loc", "msg"} for e in r.json()["detail"])
    assert "ud800" not in r.text


async def test_login_missing_field_does_not_echo_password(client, create_user):
    user = create_user()
    body = json.dumps({"email": user.email, "pasword": user.password}).encode()
    r = await client.post("/api/auth/login", content=body, headers={**JSON, "Origin": ORIGIN})
    assert r.status_code == 422
    assert r.json() == {
        "detail": [{"type": "missing", "loc": ["body", "password"], "msg": "Field required"}]
    }
    assert user.password not in r.text


async def test_create_job_lone_surrogate_format_422(client, create_user, login, csrf_headers):
    user = create_user()
    await login(client, user)
    body = json.dumps(
        {
            "object_key": f"uploads/{user.id}/abc/source.wav",
            "model": "tiny",
            "output_formats": ["\ud800"],
        }
    ).encode()
    r = await client.post("/api/jobs", content=body, headers=csrf_headers(client, extra=JSON))
    assert r.status_code == 422, r.text
    (err,) = r.json()["detail"]
    assert err["loc"] == ["body", "output_formats"]
    assert "ud800" not in r.text
