"""422 responses: no submitted input, and they render even for lone surrogates."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from httpx import ASGITransport, AsyncClient

from app.auth.schemas import LocalLoginRequest
from app.errors import sanitize_validation_errors, validation_exception_handler
from app.jobs.schemas import JobCreateRequest

pytestmark = pytest.mark.unit

SECRET = "Sup3rSecret-Passw0rd!"  # noqa: S105 — must never come back in a 422  # nosec B105


def _mini_app() -> FastAPI:
    mini = FastAPI()
    mini.add_exception_handler(RequestValidationError, validation_exception_handler)

    @mini.post("/login")
    async def login(payload: LocalLoginRequest) -> dict[str, bool]:
        return {"ok": True}

    @mini.post("/jobs")
    async def jobs(payload: JobCreateRequest) -> dict[str, bool]:
        return {"ok": True}

    return mini


async def _post(path: str, body: bytes):
    async with AsyncClient(transport=ASGITransport(app=_mini_app()), base_url="http://t") as c:
        return await c.post(path, content=body, headers={"Content-Type": "application/json"})


def test_sanitize_keeps_type_loc_msg_only():
    errors = [
        {
            "type": "missing",
            "loc": ("body", "password"),
            "msg": "Field required",
            "input": {"email": "a@example.com", "pasword": SECRET},
            "ctx": {"error": ValueError(SECRET)},
            "url": "https://errors.pydantic.dev/",
        },
        {"type": "string_too_long", "loc": ("body", "items", 3), "msg": "too long"},
    ]
    assert sanitize_validation_errors(errors) == [
        {"type": "missing", "loc": ["body", "password"], "msg": "Field required"},
        {"type": "string_too_long", "loc": ["body", "items", 3], "msg": "too long"},
    ]


def test_sanitize_escapes_lone_surrogates():
    out = sanitize_validation_errors(
        [{"type": "value_error", "loc": ("body", "k\ud800"), "msg": "bad \udfff ü"}]
    )
    assert out == [{"type": "value_error", "loc": ["body", "k\\ud800"], "msg": "bad \\udfff ü"}]
    # Encodes as UTF-8 the way JSONResponse renders it (this raised before).
    json.dumps(out, ensure_ascii=False).encode("utf-8")


def test_app_registers_the_handler():
    from app.main import app

    assert app.exception_handlers[RequestValidationError] is validation_exception_handler


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        # A lone surrogate as a JSON escape and as raw bytes (json.loads decodes
        # bytes with "surrogatepass"), in a str field, in EmailStr and in a list.
        b'{"email": "a@example.com", "password": "\\ud800"}',
        b'{"email": "a@example.com", "password": "\xed\xa0\x80"}',
        b'{"email": "\\udfff@example.com", "password": "x"}',
        b'["\\ud800"]',
    ],
)
async def test_lone_surrogate_gives_422_not_500(body):
    r = await _post("/login", body)
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail and all(set(e) == {"type", "loc", "msg"} for e in detail)
    assert "ud800" not in r.text and "udfff" not in r.text


@pytest.mark.asyncio
async def test_missing_field_does_not_echo_the_body():
    r = await _post("/login", json.dumps({"email": "a@example.com", "pasword": SECRET}).encode())
    assert r.status_code == 422
    assert r.json() == {
        "detail": [{"type": "missing", "loc": ["body", "password"], "msg": "Field required"}]
    }
    assert SECRET not in r.text


@pytest.mark.asyncio
async def test_invalid_output_format_not_echoed():
    body = {
        "object_key": "uploads/x/y/s.wav",
        "model": "tiny",
        "output_formats": ["\ud800", SECRET],
    }
    r = await _post("/jobs", json.dumps(body).encode())
    assert r.status_code == 422
    (err,) = r.json()["detail"]
    assert err["loc"] == ["body", "output_formats"]
    assert err["msg"].startswith("Value error, Ungültige Formate. Erlaubt:")
    assert SECRET not in r.text
    assert "ud800" not in r.text


@pytest.mark.asyncio
async def test_malformed_json_still_422():
    r = await _post("/login", b'{"email": "a@exa')
    assert r.status_code == 422
    (err,) = r.json()["detail"]
    assert err["type"] == "json_invalid"
    assert err["loc"][0] == "body" and isinstance(err["loc"][1], int)
