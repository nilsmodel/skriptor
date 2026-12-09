"""The pure ASGI middlewares beyond plain HTTP requests: lifespan events pass through
untouched and unlogged, the subpath prefix reaches HTTP and WebSocket scopes only, route
templates come out right for routes the app's route tree cannot name (and a route whose
path is no template string is never logged as one), and a request whose app fails
before it answers is logged as a 500."""

from __future__ import annotations

import re

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import BaseRoute, Host, Route, Router
from structlog.testing import capture_logs

from app.request_log import UNMATCHED, RequestLogMiddleware, route_of, route_template
from app.root_path import RootPathMiddleware

pytestmark = pytest.mark.unit


async def _ok(request) -> PlainTextResponse:
    return PlainTextResponse("ok")


class _Inner:
    """Records the scopes the wrapped app receives."""

    def __init__(self) -> None:
        self.scopes: list[dict] = []

    async def __call__(self, scope, receive, send) -> None:
        self.scopes.append(dict(scope))


class _PatternRoute(BaseRoute):
    """A custom route type that matches by a compiled pattern: its ``path`` is no
    template string (the pattern may name tokens that must not reach the log)."""

    def __init__(self, pattern: str) -> None:
        self.path = re.compile(pattern)


@pytest.mark.asyncio
async def test_request_log_passes_lifespan_events_through_without_a_line():
    inner = _Inner()
    with capture_logs() as logs:
        await RequestLogMiddleware(inner)({"type": "lifespan"}, None, None)
    assert inner.scopes == [{"type": "lifespan"}]
    assert logs == []


@pytest.mark.asyncio
async def test_root_path_is_set_for_requests_only():
    inner = _Inner()
    middleware = RootPathMiddleware(inner, root_path="/whisperx")
    for kind in ("http", "websocket", "lifespan"):
        await middleware({"type": kind}, None, None)
    assert [s.get("root_path") for s in inner.scopes] == ["/whisperx", "/whisperx", None]


def test_route_template_without_an_app_is_the_routes_own_path():
    route = Route("/items/{item_id}", _ok)
    assert route_template({"route": route}) == "/items/{item_id}"


def test_a_route_without_a_path_is_logged_as_unmatched():
    files = Host("files.example.com", app=Router([]))  # matches by host, has no path
    assert route_template({"route": files}) is None
    assert route_of({"route": files}) == UNMATCHED
    assert route_of({}) == UNMATCHED


def test_routes_without_a_path_in_the_tree_are_skipped():
    items = Route("/api/items/{item_id}", _ok)
    app = Starlette(routes=[Host("files.example.com", app=Router([])), items])
    assert route_template({"route": items, "app": app}) == "/api/items/{item_id}"
    # A route the tree does not know keeps its own path.
    stray = Route("/stray/{x}", _ok)
    assert route_template({"route": stray, "app": app}) == "/stray/{x}"


def test_a_path_that_is_no_template_string_is_never_logged():
    legacy = _PatternRoute(r"^/legacy/export/(?P<token>[^/]+)$")
    # Neither as the route's own path ...
    assert route_template({"route": legacy}) is None
    assert route_of({"route": legacy}) == UNMATCHED
    # ... nor from the app's route tree.
    app = Starlette(routes=[legacy, Route("/api/items/{item_id}", _ok)])
    assert route_template({"route": legacy, "app": app}) is None
    assert route_of({"route": legacy, "app": app}) == UNMATCHED


@pytest.mark.asyncio
async def test_a_request_whose_app_fails_before_answering_is_logged_as_500():
    async def _fails(scope, receive, send) -> None:
        raise RuntimeError("database gone")

    scope = {"type": "http", "method": "GET", "route": Route("/api/items/{item_id}", _ok)}
    with capture_logs() as logs, pytest.raises(RuntimeError, match="database gone"):
        await RequestLogMiddleware(_fails)(scope, None, None)
    assert [(e["event"], e["method"], e["route"], e["status"]) for e in logs] == [
        ("http_request", "GET", "/api/items/{item_id}", 500)
    ]
