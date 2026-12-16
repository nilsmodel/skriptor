"""Stand-ins for what sits outside the API in the OIDC and subpath tests.

* ``FakeIdP`` plays Keycloak: it mints real RS256 tokens with a test key. The app
  checks them with the real PyJWKClient (kid lookup, key parsing) over a static JWKS
  and reaches the token endpoint through an httpx ``MockTransport``.
* ``handle_path`` plays the inner Caddy of a subpath install (``handle_path``
  strips the ``/{BASE_SEG}`` prefix before the request reaches the API).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from functools import cache
from types import SimpleNamespace
from urllib.parse import parse_qsl

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from jwt import PyJWKClient
from jwt.algorithms import RSAAlgorithm

ISSUER = "https://sso.example.com/realms/skriptor"  # public URL: browser + token "iss"
INTERNAL = "http://keycloak:8080/realms/skriptor"  # back channel: token endpoint + JWKS
KID = "test-signing-key"
# The fake IdP's client secret and the OAuth token type: test values, not credentials.
CLIENT_SECRET = "test-oidc-client-secret"  # nosec B105  # client secret of the fake IdP
TOKEN_TYPE = "Bearer"  # nosec B105  # OAuth token type, not a token


@cache
def rsa_key(name: str) -> rsa.RSAPrivateKey:
    """RSA keys are slow to generate: one per name and test session."""
    # 3072 bits: Semgrep (insufficient-rsa-key-size) blocks 2048 as legacy only.
    return rsa.generate_private_key(public_exponent=65537, key_size=3072)


def s256(verifier: str) -> str:
    """PKCE code challenge (RFC 7636, S256)."""
    return _b64(hashlib.sha256(verifier.encode()).digest())


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class FakeIdP:
    def __init__(self, client_id: str) -> None:
        self.client_id = client_id
        self.key = rsa_key("idp")  # published in the JWKS
        self.signer = self.key  # signs the issued tokens (swap in a foreign key)
        self.nonce: str | None = None  # the app's nonce, read from the authorize URL
        self.id_claims: dict = {}  # merged into issued ID tokens (None drops a claim)
        self.access_claims: dict = {}  # merged into issued access tokens
        self.expires_in = 300
        self.status = 200  # token endpoint HTTP status
        self.requests: list[tuple[str, dict]] = []  # (URL, form) POSTed to the token endpoint
        self.jwks_uris: list[str] = []  # URIs the app built a JWKS client for
        self.issued: dict = {}  # the last token response

    def claims(self, **overrides) -> dict:
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": self.client_id,
            "sub": "kc-subject-1",
            "iat": now,
            "exp": now + 300,
            **overrides,
        }
        return {k: v for k, v in claims.items() if v is not None}

    def sign(self, claims: dict, *, key: rsa.RSAPrivateKey | None = None, kid: str = KID) -> str:
        return jwt.encode(claims, key or self.signer, algorithm="RS256", headers={"kid": kid})

    def forge(self, alg: str, claims: dict) -> str:
        """Unsigned (alg=none) or HS256 keyed with the IdP's PUBLIC key (alg confusion).
        Built by hand: PyJWT refuses to sign either."""
        header = _b64(json.dumps({"alg": alg, "typ": "JWT", "kid": KID}).encode())
        signing_input = f"{header}.{_b64(json.dumps(claims).encode())}"
        sig = b""
        if alg == "HS256":
            pem = self.key.public_key().public_bytes(
                Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
            )
            sig = hmac.new(pem, signing_input.encode(), hashlib.sha256).digest()
        return f"{signing_input}.{_b64(sig)}"

    def jwks(self) -> dict:
        jwk = RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        return {"keys": [{**jwk, "kid": KID, "use": "sig", "alg": "RS256"}]}

    def token_endpoint(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((str(request.url), dict(parse_qsl(request.content.decode()))))
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "invalid_grant"})
        id_claims = {
            "nonce": self.nonce,
            "email": "alice@example.com",
            "email_verified": True,
            "name": "Alice Example",
            **self.id_claims,
        }
        self.issued = {
            "access_token": self.sign(self.claims(aud="account", **self.access_claims)),
            "id_token": self.sign(self.claims(**id_claims)),
            "refresh_token": f"refresh-token-{len(self.requests)}",
            "expires_in": self.expires_in,
            "token_type": TOKEN_TYPE,
        }
        return httpx.Response(200, json=self.issued)


def install_fake_idp(monkeypatch) -> FakeIdP:
    """Point app.auth.oidc at a FakeIdP: public issuer, internal back channel."""
    from app.auth import oidc
    from app.config import settings

    idp = FakeIdP(settings.oidc_client_id)

    class _JWKClient(PyJWKClient):
        def __init__(self, uri: str, **kwargs) -> None:
            idp.jwks_uris.append(uri)
            super().__init__(uri, **kwargs)

        def fetch_data(self) -> dict:  # the IdP's JWKS, without a network fetch
            return idp.jwks()

    def _async_client(**kwargs) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(idp.token_endpoint), **kwargs)

    monkeypatch.setattr(settings, "oidc_issuer", ISSUER)
    monkeypatch.setattr(settings, "oidc_internal_url", INTERNAL)
    monkeypatch.setattr(settings, "oidc_client_secret", CLIENT_SECRET)
    monkeypatch.setattr(oidc, "PyJWKClient", _JWKClient)
    monkeypatch.setattr(oidc, "_jwks_client", None)  # rebuilt lazily from the above
    # oidc.py only uses httpx.AsyncClient; a module-local stand-in keeps every other
    # httpx client (the tests' own ASGI clients) real.
    monkeypatch.setattr(oidc, "httpx", SimpleNamespace(AsyncClient=_async_client))
    return idp


def handle_path(app, prefix: str):
    """Strip ``prefix`` like Caddy's ``handle_path`` before the app sees the request."""

    async def _app(scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(prefix + "/"):
            path = scope["path"][len(prefix) :]
            scope = {**scope, "path": path, "raw_path": path.encode()}
        await app(scope, receive, send)

    return _app
