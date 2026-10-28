"""Proxy-header trust — uvicorn must take X-Forwarded-* only from private peers.

Rate limiting and the audit log key on ``request.client.host``, which uvicorn's
ProxyHeadersMiddleware derives from X-Forwarded-For for trusted peers only.
"""

from __future__ import annotations

import pathlib
import re

import pytest
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

pytestmark = pytest.mark.unit

_DOCKERFILE = (pathlib.Path(__file__).resolve().parent.parent / "Dockerfile").read_text()


def _image_allow_ips() -> str:
    m = re.search(r'^ENV FORWARDED_ALLOW_IPS="([^"]+)"$', _DOCKERFILE, re.M)
    assert m, "api image must pin FORWARDED_ALLOW_IPS"
    return m.group(1)


def test_api_image_does_not_trust_every_peer():
    # An explicit CLI flag would override the ENV default.
    assert '"--forwarded-allow-ips"' not in _DOCKERFILE
    assert "*" not in _image_allow_ips()


async def _resolved_client(peer: str, xff: str) -> str:
    seen: dict[str, str] = {}

    async def app(scope, receive, send):
        seen["host"] = scope["client"][0]

    scope = {
        "type": "http",
        "scheme": "http",
        "client": (peer, 40000),
        "headers": [(b"x-forwarded-for", xff.encode())],
    }
    await ProxyHeadersMiddleware(app, trusted_hosts=_image_allow_ips())(scope, None, None)
    return seen["host"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("peer", "xff", "expected"),
    [
        # Caddy on a Docker bridge network forwards the real client IP.
        ("172.20.0.5", "203.0.113.7", "203.0.113.7"),
        # A private (LAN) client behind Caddy still resolves to itself.
        ("192.168.48.3", "10.1.2.3", "10.1.2.3"),
        # Multi-hop: the right-most untrusted entry wins, not a spoofed left-most one.
        ("172.20.0.5", "198.51.100.66, 203.0.113.7", "203.0.113.7"),
        # A non-private peer cannot set the client IP at all.
        ("203.0.113.9", "198.51.100.1", "203.0.113.9"),
    ],
)
async def test_client_ip_resolution(peer, xff, expected):
    assert await _resolved_client(peer, xff) == expected
