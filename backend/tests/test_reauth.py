"""Re-authentication helpers (app/auth/reauth.py) and the ID token's auth_time
(app/auth/oidc.py): pure logic, no Docker needed."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from app.auth import oidc
from app.auth.reauth import SSO_REAUTH_MAX_AGE, sso_reauth_fresh, sso_reauth_until
from app.security.sessions import SessionData

pytestmark = pytest.mark.unit

_CSRF_SECRET = "s"  # nosec B105  # dummy session field


def _session(auth_method: str, auth_time: float | None) -> SessionData:
    return SessionData(
        user_id="u",
        auth_method=auth_method,
        csrf_secret=_CSRF_SECRET,
        created_at=0,
        last_seen=0,
        auth_time=auth_time,
    )


def test_sso_reauth_freshness():
    now = 1_800_000_000.0
    assert sso_reauth_fresh(_session("keycloak", now - 10), now=now)
    assert sso_reauth_fresh(_session("keycloak", now - SSO_REAUTH_MAX_AGE), now=now)
    assert not sso_reauth_fresh(_session("keycloak", now - SSO_REAUTH_MAX_AGE - 1), now=now)
    assert not sso_reauth_fresh(_session("keycloak", now + 3600), now=now)  # clock nonsense
    assert not sso_reauth_fresh(_session("keycloak", None), now=now)
    assert not sso_reauth_fresh(_session("local", now), now=now)
    assert sso_reauth_until(_session("local", now)) is None
    assert sso_reauth_until(_session("keycloak", now)) == datetime.fromtimestamp(
        now + SSO_REAUTH_MAX_AGE, tz=UTC
    )


def test_sessions_stored_before_the_field_load_without_auth_time():
    old = {
        "user_id": "u",
        "auth_method": "keycloak",
        "csrf_secret": _CSRF_SECRET,
        "created_at": 1.0,
        "last_seen": 1.0,
    }
    assert SessionData.model_validate_json(json.dumps(old)).auth_time is None


@pytest.mark.parametrize(
    ("claims", "expected"),
    [
        ({"auth_time": 1_700_000_000}, 1_700_000_000.0),
        ({"auth_time": 1_700_000_000.5}, 1_700_000_000.5),
        ({}, None),
        ({"auth_time": "1700000000"}, None),
        ({"auth_time": True}, None),
        ({"auth_time": 10**12}, None),  # in the future
    ],
)
def test_auth_time_from_claims(claims, expected):
    assert oidc.auth_time_from_claims(claims) == expected
