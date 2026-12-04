"""OIDC (Keycloak) client — BFF pattern with front/back-channel URL split.

The browser talks to Keycloak via the PUBLIC issuer URL (authorize + logout); the
backend performs token exchange + JWKS validation over the INTERNAL URL. Tokens in
minted by Keycloak carry the public issuer, which is what we validate against. This
avoids any TLS/CA trust between the backend and the bundled dev Keycloak.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx
import jwt
from jwt import PyJWKClient

from app.config import settings
from app.logging_config import get_logger

log = get_logger(__name__)

_STATE_PREFIX = "oidc:state:"
_STATE_TTL = 600  # seconds
_LEEWAY = 30


class OIDCError(Exception):
    pass


@dataclass(frozen=True)
class Endpoints:
    issuer: str
    authorize: str
    token: str
    jwks: str
    userinfo: str
    end_session: str


def endpoints() -> Endpoints:
    pub = settings.oidc_public_base
    back = settings.oidc_backchannel_base
    return Endpoints(
        issuer=pub,
        authorize=f"{pub}/protocol/openid-connect/auth",
        token=f"{back}/protocol/openid-connect/token",
        jwks=f"{back}/protocol/openid-connect/certs",
        userinfo=f"{back}/protocol/openid-connect/userinfo",
        end_session=f"{pub}/protocol/openid-connect/logout",
    )


def redirect_uri() -> str:
    # rstrip so a trailing slash in app_public_url can't produce a double slash
    # (the callback must byte-match the URI registered on the OIDC client).
    return f"{settings.app_public_url.rstrip('/')}/api/auth/oidc/callback"


_jwks_client: PyJWKClient | None = None


def _jwks() -> PyJWKClient:
    global _jwks_client
    if _jwks_client is None:
        _jwks_client = PyJWKClient(endpoints().jwks, cache_keys=True)
    return _jwks_client


# ---- PKCE + state ------------------------------------------------------
def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


async def start_login(
    redis, return_to: str | None = None, *, reauth: bool = False
) -> tuple[str, str]:
    """Create PKCE/state, persist them, return (authorization URL, state).

    The caller must bind ``state`` to the initiating browser (HttpOnly cookie) and
    re-check it in the callback to prevent login-CSRF / session fixation.

    ``reauth``: the person must authenticate at the IdP again, even with a live
    IdP session (``prompt=login``, ``max_age=0``; app/auth/reauth.py). The ID
    token then has to carry a fresh ``auth_time``.
    """
    state = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64)

    import json

    stored = {"nonce": nonce, "verifier": verifier, "return_to": return_to or "/"}
    if reauth:
        stored.update(reauth=True, started_at=time.time())
    await redis.set(f"{_STATE_PREFIX}{state}", json.dumps(stored), ex=_STATE_TTL)

    params = {
        "client_id": settings.oidc_client_id,
        "response_type": "code",
        "scope": settings.oidc_scopes,
        "redirect_uri": redirect_uri(),
        "state": state,
        "nonce": nonce,
        "code_challenge": _challenge(verifier),
        "code_challenge_method": "S256",
    }
    if reauth:
        params.update(prompt="login", max_age="0")
    return f"{endpoints().authorize}?{urlencode(params)}", state


async def pop_state(redis, state: str) -> dict | None:
    import json

    key = f"{_STATE_PREFIX}{state}"
    raw = await redis.get(key)
    if not raw:
        return None
    await redis.delete(key)  # single-use
    return json.loads(raw)


# ---- Token exchange + validation ---------------------------------------
async def exchange_code(code: str, verifier: str) -> dict:
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri(),
        "client_id": settings.oidc_client_id,
        "client_secret": settings.oidc_client_secret,
        "code_verifier": verifier,
    }
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(endpoints().token, data=data)
    if resp.status_code != 200:
        raise OIDCError(f"token endpoint returned {resp.status_code}")
    return resp.json()


def _decode(token: str, *, verify_aud: bool) -> dict:
    signing_key = _jwks().get_signing_key_from_jwt(token).key
    options = {"require": ["exp", "iat"], "verify_aud": verify_aud}
    return jwt.decode(
        token,
        signing_key,
        algorithms=["RS256"],
        audience=settings.oidc_client_id if verify_aud else None,
        issuer=endpoints().issuer,
        leeway=_LEEWAY,
        options=options,
    )


def validate_id_token(id_token: str, expected_nonce: str) -> dict:
    claims = _decode(id_token, verify_aud=True)
    if claims.get("nonce") != expected_nonce:
        raise OIDCError("nonce mismatch")
    return claims


def auth_time_from_claims(claims: dict) -> float | None:
    """The ID token's ``auth_time`` (when the person authenticated at the IdP), or
    None when it is missing, not a number or in the future (beyond the leeway)."""
    value = claims.get("auth_time")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if value > time.time() + _LEEWAY:
        return None
    return float(value)


def roles_from_claims(claims: dict) -> list[str]:
    """Realm roles + roles of OUR client only.

    With Keycloak's default "Full Scope Allowed", resource_access carries the
    user's roles of EVERY client - a same-named role on another client must not
    grant app admin.
    """
    roles: set[str] = set(claims.get("realm_access", {}).get("roles", []))
    own_client = claims.get("resource_access", {}).get(settings.oidc_client_id, {})
    roles.update(own_client.get("roles", []))
    return sorted(roles)


def has_required_role(roles: list[str]) -> bool:
    """Whether an SSO sign-in with these roles (realm + own client, see
    ``roles_from_claims``) may proceed: always while OIDC_REQUIRED_ROLES is empty,
    otherwise with one of those roles or an OIDC_ADMIN_ROLES role (an account the
    IdP makes an app admin must never be locked out by a forgotten role)."""
    required = settings.oidc_required_roles_list
    if not required:
        return True
    allowed = set(required) | set(settings.oidc_admin_roles_list)
    return bool(allowed.intersection(roles))


def extract_roles(access_token: str) -> list[str]:
    """Read realm + own-client roles from the access token."""
    try:
        # Access-token audience is often 'account'; we validate sig/iss/exp only.
        claims = _decode(access_token, verify_aud=False)
    except Exception as exc:  # noqa: BLE001
        log.warning("access_token_decode_failed", error=str(exc))
        return []
    return roles_from_claims(claims)


# ---- Refresh + logout --------------------------------------------------
async def refresh_tokens(refresh_token: str) -> dict:
    data = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": settings.oidc_client_id,
        "client_secret": settings.oidc_client_secret,
    }
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(endpoints().token, data=data)
    if resp.status_code != 200:
        raise OIDCError(f"refresh returned {resp.status_code}")
    return resp.json()


def tokens_from_response(payload: dict):
    from app.security.sessions import OIDCTokens

    return OIDCTokens(
        access_token=payload["access_token"],
        refresh_token=payload.get("refresh_token"),
        id_token=payload.get("id_token"),
        expires_at=time.time() + float(payload.get("expires_in", 300)),
    )


async def ensure_valid_oidc(sid: str, data) -> bool:
    """Refresh the OIDC access token if near expiry. Returns False if the Keycloak
    session can no longer be refreshed, or if the refreshed token lacks every
    OIDC_REQUIRED_ROLES role (the role was taken away since the sign-in); the
    caller must then end the app session."""
    tokens = data.oidc
    if tokens is None:
        return True
    if time.time() < tokens.expires_at - 60:
        return True
    if not tokens.refresh_token:
        return False
    try:
        payload = await refresh_tokens(tokens.refresh_token)
    except OIDCError:
        return False
    refreshed = tokens_from_response(payload)
    if settings.oidc_required_roles_list and not has_required_role(
        extract_roles(refreshed.access_token)
    ):
        log.info("oidc_required_role_lost")
        return False
    data.oidc = refreshed
    from app.security.sessions import persist_session

    await persist_session(sid, data)
    return True


def build_logout_url(id_token: str | None) -> str:
    params = {
        "post_logout_redirect_uri": settings.app_public_url.rstrip("/"),
        "client_id": settings.oidc_client_id,
    }
    if id_token:
        params["id_token_hint"] = id_token
    return f"{endpoints().end_session}?{urlencode(params)}"
