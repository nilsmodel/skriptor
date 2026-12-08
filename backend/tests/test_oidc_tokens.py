"""OIDC token checks (app/auth/oidc.py) against a fake IdP: only RS256 tokens signed
with a key from the IdP's JWKS and carrying our issuer, audience and nonce count."""

from __future__ import annotations

import time

import jwt
import pytest

from app.auth import oidc
from app.config import settings
from tests.fakes import CLIENT_SECRET, INTERNAL, ISSUER, install_fake_idp, rsa_key

pytestmark = pytest.mark.unit

NONCE = "nonce-123"
EVIL_ISSUER = "https://evil.example.com/realms/skriptor"


@pytest.fixture
def idp(monkeypatch):
    return install_fake_idp(monkeypatch)


def _id_token(idp, **claims) -> str:
    return idp.sign(idp.claims(nonce=NONCE, **claims))


def test_valid_id_token_is_accepted(idp):
    claims = oidc.validate_id_token(_id_token(idp), NONCE)
    assert (claims["iss"], claims["sub"]) == (ISSUER, "kc-subject-1")
    # Keys come over the back channel; the issuer is the public URL.
    assert idp.jwks_uris == [f"{INTERNAL}/protocol/openid-connect/certs"]


@pytest.mark.parametrize(
    ("claims", "error"),
    [
        ({"iss": EVIL_ISSUER}, jwt.InvalidIssuerError),
        ({"iss": INTERNAL}, jwt.InvalidIssuerError),  # the back-channel URL is no issuer
        ({"aud": "another-client"}, jwt.InvalidAudienceError),
        ({"aud": None}, jwt.MissingRequiredClaimError),
        ({"exp": None}, jwt.MissingRequiredClaimError),
        ({"iat": None}, jwt.MissingRequiredClaimError),
    ],
)
def test_id_token_claims_are_enforced(idp, claims, error):
    with pytest.raises(error):
        oidc.validate_id_token(_id_token(idp, **claims), NONCE)


def test_expiry_allows_only_the_clock_leeway(idp):
    now = int(time.time())
    oidc.validate_id_token(_id_token(idp, exp=now - 10), NONCE)  # within the 30 s leeway
    with pytest.raises(jwt.ExpiredSignatureError):
        oidc.validate_id_token(_id_token(idp, exp=now - 60), NONCE)


@pytest.mark.parametrize("nonce", ["nonce-of-another-login", None])
def test_nonce_must_match_the_login(idp, nonce):
    with pytest.raises(oidc.OIDCError, match="nonce"):
        oidc.validate_id_token(idp.sign(idp.claims(nonce=nonce)), NONCE)


def test_foreign_signing_key_is_rejected(idp):
    token = idp.sign(idp.claims(nonce=NONCE), key=rsa_key("attacker"))
    with pytest.raises(jwt.InvalidSignatureError):
        oidc.validate_id_token(token, NONCE)


def test_unknown_kid_is_rejected(idp):
    token = idp.sign(idp.claims(nonce=NONCE), kid="attacker-key")
    with pytest.raises(jwt.PyJWKClientError):
        oidc.validate_id_token(token, NONCE)


@pytest.mark.parametrize("alg", ["none", "HS256"])
def test_unsigned_and_alg_confusion_tokens_are_rejected(idp, alg):
    with pytest.raises(jwt.InvalidAlgorithmError):
        oidc.validate_id_token(idp.forge(alg, idp.claims(nonce=NONCE)), NONCE)


def test_roles_come_only_from_a_validly_signed_access_token(idp):
    admin = idp.claims(aud="account", realm_access={"roles": ["skriptor-admin"]})
    assert oidc.extract_roles(idp.sign(admin)) == ["skriptor-admin"]
    for forged in (
        idp.forge("none", admin),
        idp.forge("HS256", admin),
        idp.sign(admin, key=rsa_key("attacker")),
        idp.sign({**admin, "iss": EVIL_ISSUER}),
        idp.sign({**admin, "exp": int(time.time()) - 60}),
    ):
        assert oidc.extract_roles(forged) == []


@pytest.mark.asyncio
async def test_code_exchange_sends_pkce_verifier_over_the_back_channel(idp):
    tokens = await oidc.exchange_code("auth-code", "pkce-verifier")
    assert tokens == idp.issued
    assert idp.requests == [
        (
            f"{INTERNAL}/protocol/openid-connect/token",
            {
                "grant_type": "authorization_code",
                "code": "auth-code",
                "redirect_uri": f"{settings.app_public_url}/api/auth/oidc/callback",
                "client_id": settings.oidc_client_id,
                "client_secret": CLIENT_SECRET,
                "code_verifier": "pkce-verifier",
            },
        )
    ]


@pytest.mark.asyncio
async def test_token_endpoint_error_raises(idp):
    idp.status = 400
    with pytest.raises(oidc.OIDCError):
        await oidc.exchange_code("auth-code", "pkce-verifier")
