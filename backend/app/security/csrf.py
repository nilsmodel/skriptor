"""Signed double-submit CSRF protection for the cookie session.

The CSRF token is an HMAC over the session id + a per-session secret, so it is
unforgeable and bound to exactly one session. It is delivered in a readable
(non-HttpOnly) ``__Host-csrftoken`` cookie; the SPA echoes it back in the
``X-CSRF-Token`` header on every mutating request. Combined with SameSite=Lax
and an Origin allowlist, this defeats CSRF.
"""

from __future__ import annotations

import hashlib
import hmac

from fastapi import Request, Response

from app.config import settings

CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


def make_token(sid: str, csrf_secret: str) -> str:
    msg = f"{sid}:{csrf_secret}".encode()
    return hmac.new(settings.app_secret_key.encode(), msg, hashlib.sha256).hexdigest()


def set_csrf_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=settings.effective_csrf_cookie_name,
        value=token,
        httponly=False,  # readable by the SPA so it can echo the header
        secure=settings.cookie_secure,
        samesite="lax",
        path=settings.cookie_path,
    )


def clear_csrf_cookie(response: Response) -> None:
    response.delete_cookie(
        key=settings.effective_csrf_cookie_name,
        path=settings.cookie_path,
        secure=settings.cookie_secure,
        samesite="lax",
    )


def _origin_allowed(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        # Non-browser client (no Origin). The CSRF token still gates the request.
        return True
    return origin.rstrip("/") in {o.rstrip("/") for o in settings.cors_origins}


def validate(request: Request, sid: str, csrf_secret: str) -> bool:
    if not _origin_allowed(request):
        return False
    header = request.headers.get(CSRF_HEADER)
    cookie = request.cookies.get(settings.effective_csrf_cookie_name)
    expected = make_token(sid, csrf_secret)
    if not header or not cookie:
        return False
    # Constant-time comparisons; header must equal both the cookie and the HMAC.
    return hmac.compare_digest(header, cookie) and hmac.compare_digest(header, expected)
