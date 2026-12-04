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

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.logging_config import get_logger

log = get_logger("http")

_QUIET = frozenset({"/api/healthz", "/api/readyz", "/api/metrics"})
UNMATCHED = "<unmatched>"


def route_of(scope: Scope) -> str:
    """The template of the route that served the request (FastAPI puts the
    matched route into the scope), never the concrete path."""
    route = scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else UNMATCHED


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
