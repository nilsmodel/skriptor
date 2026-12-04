"""RequestMetricsMiddleware: bounded labels (route template, method allowlist, status
class) and errors counted as 5xx even when the app raises."""

from __future__ import annotations

import pytest
from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient
from prometheus_client import CollectorRegistry

from app.metrics import REQUEST_DURATION, RequestMetricsMiddleware

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

_COUNT = "whisperx_http_request_duration_seconds_count"


def _app() -> FastAPI:
    app = FastAPI()

    @app.api_route("/items/{item_id}", methods=["GET", "PROPFIND"])
    async def item(item_id: str) -> dict[str, str]:
        return {"id": item_id}

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("boom")

    # Included under a prefix like the app's routers (include_router(..., prefix="/api")).
    jobs = APIRouter(prefix="/jobs")

    @jobs.get("/{job_id}")
    async def job(job_id: str) -> dict[str, str]:
        return {"id": job_id}

    app.include_router(jobs, prefix="/api")
    app.add_middleware(RequestMetricsMiddleware)
    return app


def _count(method: str, route: str, status: str) -> float:
    # The histogram is process-wide (other tests add to it): compare differences.
    registry = CollectorRegistry()
    registry.register(REQUEST_DURATION)
    labels = {"method": method, "route": route, "status": status}
    return registry.get_sample_value(_COUNT, labels) or 0.0


async def _request(method: str, path: str) -> int:
    transport = ASGITransport(app=_app(), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        return (await client.request(method, path)).status_code


@pytest.mark.parametrize(
    ("method", "path", "code", "labels"),
    [
        ("GET", "/items/4711", 200, ("GET", "/items/{item_id}", "2xx")),
        ("GET", "/nothing/4711", 404, ("GET", "unmatched", "4xx")),
        ("GET", "/boom", 500, ("GET", "/boom", "5xx")),
        # The full template of an included route, prefixes included.
        ("GET", "/api/jobs/4711", 200, ("GET", "/api/jobs/{job_id}", "2xx")),
        # Methods outside the allowlist share one label value.
        ("PROPFIND", "/items/1", 200, ("OTHER", "/items/{item_id}", "2xx")),
    ],
)
async def test_request_is_counted_with_bounded_labels(method, path, code, labels):
    before = _count(*labels)
    assert await _request(method, path) == code
    assert _count(*labels) == before + 1


async def test_non_http_scopes_pass_through():
    seen: list[str] = []

    async def inner(scope, receive, send) -> None:
        seen.append(scope["type"])

    await RequestMetricsMiddleware(inner)({"type": "lifespan"}, None, None)
    assert seen == ["lifespan"]
