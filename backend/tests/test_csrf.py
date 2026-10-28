"""CSRF double-submit token logic."""

from types import SimpleNamespace

import pytest

from app.config import settings
from app.security import csrf

pytestmark = pytest.mark.unit


class _Headers(dict):
    def get(self, k, default=None):
        return super().get(k.lower(), default)


def _req(origin=None, header=None, cookie=None):
    h = _Headers()
    if origin is not None:
        h["origin"] = origin
    if header is not None:
        h[csrf.CSRF_HEADER.lower()] = header
    cookies = {}
    if cookie is not None:
        cookies[settings.effective_csrf_cookie_name] = cookie
    return SimpleNamespace(headers=h, cookies=cookies)


def test_make_token_deterministic_and_bound():
    t1 = csrf.make_token("sid1", "secretA")
    assert t1 == csrf.make_token("sid1", "secretA")
    assert t1 != csrf.make_token("sid2", "secretA")
    assert t1 != csrf.make_token("sid1", "secretB")


def test_validate_happy_path():
    token = csrf.make_token("sid1", "secretA")
    req = _req(origin=settings.app_public_url, header=token, cookie=token)
    assert csrf.validate(req, "sid1", "secretA") is True


def test_validate_rejects_bad_origin():
    token = csrf.make_token("sid1", "secretA")
    req = _req(origin="https://evil.example", header=token, cookie=token)
    assert csrf.validate(req, "sid1", "secretA") is False


def test_validate_rejects_header_cookie_mismatch():
    token = csrf.make_token("sid1", "secretA")
    req = _req(origin=settings.app_public_url, header=token, cookie="different")
    assert csrf.validate(req, "sid1", "secretA") is False


def test_validate_rejects_missing_header():
    token = csrf.make_token("sid1", "secretA")
    req = _req(origin=settings.app_public_url, header=None, cookie=token)
    assert csrf.validate(req, "sid1", "secretA") is False
