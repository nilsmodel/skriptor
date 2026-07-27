"""Security-header middleware (defense-in-depth; Caddy sets the edge headers too).

Also forces ``Cache-Control: no-store`` on API responses so authenticated JSON is
never cached by intermediaries or the browser.
"""

from __future__ import annotations

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.types import ASGIApp


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        headers = response.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.url.path.startswith("/api/"):
            headers["Cache-Control"] = "no-store"
        if "Server" in headers:
            del headers["Server"]
        return response
