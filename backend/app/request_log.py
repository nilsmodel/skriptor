"""One log line per API request, without personal data.

Replaces uvicorn's access log, which is switched off (``--no-access-log`` in the
image, and ``logging_config.configure_logging`` mutes the ``uvicorn.access``
logger): it wrote the client IP and the full URL with its query string, which
carries object keys, OIDC ``code``/``state`` values and single-use export
tokens, into container logs that no retention period reaches.

The line (event ``http_request``) has the method, the route template (e.g.
``/api/jobs/{job_id}``: no ids, no tokens, no query), the status and the
duration. No IP address, user agent or account. Requests no route matched are
logged as ``<unmatched>``. Health and metrics probes are not logged.
"""

from __future__ import annotations

import time
from weakref import WeakKeyDictionary

from fastapi.routing import iter_route_contexts
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.logging_config import get_logger

log = get_logger("http")

_QUIET = frozenset({"/api/healthz", "/api/readyz", "/api/metrics"})
UNMATCHED = "<unmatched>"


# Per application: id(route object) -> full route template. FastAPI (>= 0.137) keeps
# included routes as declared, so the matched route in the scope lacks the prefix
# given to include_router (``/jobs/{job_id}`` instead of ``/api/jobs/{job_id}``); the
# full template comes from the app's route tree (iter_route_contexts).
_TEMPLATES: WeakKeyDictionary[object, dict[int, str | None]] = WeakKeyDictionary()


def route_template(scope: Scope) -> str | None:
    """The full template of the route that served the request (e.g.
    ``/api/jobs/{job_id}``), never the concrete path; None when no route matched."""
    route = scope.get("route")
    if route is None:
        return None
    own = getattr(route, "path", None)
    own = own if isinstance(own, str) else None
    app = scope.get("app")  # set by Starlette before the middleware stack runs
    routes = getattr(app, "routes", None)
    if routes is None:
        return own
    table = _TEMPLATES.get(app)
    if table is None or id(route) not in table:
        # First request, or a route added after the table was built: rebuild once and
        # remember a route the tree does not know under its own path.
        table = {}
        for ctx in iter_route_contexts(routes):
            if isinstance(ctx.path, str):
                table.setdefault(id(ctx.original_route), ctx.path)
        table.setdefault(id(route), own)
        _TEMPLATES[app] = table
    return table[id(route)]


def route_of(scope: Scope) -> str:
    """The route template for the request log, ``<unmatched>`` when none matched."""
    return route_template(scope) or UNMATCHED


class RequestLogMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = 500

        async def _send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            route = route_of(scope)
            if route not in _QUIET:
                log.info(
                    "http_request",
                    method=scope.get("method"),
                    route=route,
                    status=status,
                    duration_ms=round((time.perf_counter() - started) * 1000, 1),
                )
