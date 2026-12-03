"""Constant-time compares on odd input: non-ASCII values must be rejected, not raise.

``hmac.compare_digest`` raises TypeError for non-ASCII ``str`` arguments (a 500 in
a request), so the CSRF and TOTP checks compare bytes.
"""

from types import SimpleNamespace

import pyotp
import pytest

from app.config import settings
from app.security import csrf, totp

pytestmark = pytest.mark.unit

_FULLWIDTH = str.maketrans("0123456789", "０１２３４５６７８９")


def _csrf_req(header: str, cookie: str) -> SimpleNamespace:
    headers = {"origin": settings.app_public_url, csrf.CSRF_HEADER.lower(): header}
    return SimpleNamespace(
        headers=SimpleNamespace(get=lambda k, d=None: headers.get(k.lower(), d)),
        cookies={settings.effective_csrf_cookie_name: cookie},
    )


def test_csrf_validate_non_ascii_is_false():
    token = csrf.make_token("sid1", "secretA")
    # Starlette decodes header and cookie values as latin-1, so "ö" can arrive.
    assert csrf.validate(_csrf_req("tök", "tök"), "sid1", "secretA") is False
    assert csrf.validate(_csrf_req(token, "tök"), "sid1", "secretA") is False
    assert csrf.validate(_csrf_req("tök", token), "sid1", "secretA") is False
    assert csrf.validate(_csrf_req(token, token), "sid1", "secretA") is True


def test_matched_timestep_non_ascii_is_none():
    secret = totp.generate_secret()
    assert totp.matched_timestep(secret, "ä12345") is None
    # A lone surrogate (strict UTF-8 cannot encode it) is rejected, not raised; over
    # HTTP, request validation already stops it, this covers direct callers.
    assert totp.matched_timestep(secret, "\ud80012345") is None


def test_matched_timestep_normalizes_like_pyotp_verify():
    """Full-width digits (e.g. from an IME) count, as in pyotp's verify()."""
    secret = totp.generate_secret()
    code = pyotp.TOTP(secret).now()
    wide = code.translate(_FULLWIDTH)
    assert pyotp.TOTP(secret).verify(wide, valid_window=1) is True
    ts = totp.matched_timestep(secret, code)
    assert ts is not None
    assert totp.matched_timestep(secret, wide) == ts
