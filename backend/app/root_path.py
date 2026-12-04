"""The app's external mount prefix (``BASE_PATH``) for subpath deployments.

Caddy's ``handle_path`` strips the prefix, so requests reach the app without it;
``scope["root_path"]`` adds it back where URLs are built (``request.base_url``,
``url_for``, the OpenAPI ``servers`` and the docs page). FastAPI did exactly this in
``FastAPI.__call__`` for ``FastAPI(root_path=...)``, an argument it now deprecates
(FastAPIDeprecationWarning on every start). Not ``uvicorn --root-path``: uvicorn
also prepends it to ``scope["path"]``, which changes what path-based code sees.
"""

from __future__ import annotations

from starlette.types import ASGIApp, Receive, Scope, Send


class RootPathMiddleware:
    """Set ``scope["root_path"]`` for HTTP and WebSocket requests."""

    def __init__(self, app: ASGIApp, root_path: str) -> None:
        self.app = app
        self.root_path = root_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            scope["root_path"] = self.root_path
        await self.app(scope, receive, send)
