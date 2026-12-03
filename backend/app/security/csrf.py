"""Signed double-submit CSRF protection for the cookie session.

The CSRF token is an HMAC (keyed with an HKDF subkey of ``app_secret_key``, see
app.security.keys) over the session id + a per-session secret, so it is
unforgeable and bound to exactly one session. It is
delivered in a readable (non-HttpOnly) ``__Host-csrftoken`` cookie (``wx_csrf``
under a BASE_PATH); the SPA echoes it back in the ``X-CSRF-Token`` header on every
mutating request. Combined with SameSite=Lax and an Origin allowlist, this defeats
cross-site request forgery. It does not separate apps that share the origin
(subpath mode, see docs/SECURITY.md), and the local login, which runs before a
session exists, is not covered.
"""

from __future__ import annotations

import hashlib
import hmac

from fastapi import Request, Response

from app.config import settings
from app.security.keys import CSRF_HMAC, subkey

CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
# HMAC key version, stored per session (SessionData.csrf_key_version): 2 = HKDF
# subkey. 1 = app_secret_key itself, only for sessions created by a release before
# the key separation; their cookie token stays valid until the session expires.
CSRF_KEY_VERSION = 2


def _hmac_key(version: int) -> bytes:
    if version == 1:
        return settings.app_secret_key.encode()
    return subkey(CSRF_HMAC)


def make_token(sid: str, csrf_secret: str, version: int = CSRF_KEY_VERSION) -> str:
    msg = f"{sid}:{csrf_secret}".encode()
    return hmac.new(_hmac_key(version), msg, hashlib.sha256).hexdigest()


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


def validate(request: Request, sid: str, csrf_secret: str, version: int = CSRF_KEY_VERSION) -> bool:
    if not _origin_allowed(request):
        return False
    header = request.headers.get(CSRF_HEADER)
    cookie = request.cookies.get(settings.effective_csrf_cookie_name)
    expected = make_token(sid, csrf_secret, version)
    if not header or not cookie:
        return False
    # Constant-time comparisons on bytes (on str, compare_digest raises TypeError for
    # non-ASCII input, a 500); header must equal both the cookie and the HMAC.
    given = header.encode()
    return hmac.compare_digest(given, cookie.encode()) and hmac.compare_digest(
        given, expected.encode()
    )
