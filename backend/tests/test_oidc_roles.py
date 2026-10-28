"""OIDC role extraction: realm roles + roles of our own client only."""

import pytest

from app.auth.oidc import roles_from_claims
from app.config import settings

pytestmark = pytest.mark.unit


def test_realm_roles_are_used():
    claims = {"realm_access": {"roles": ["skriptor-admin", "offline_access"]}}
    assert roles_from_claims(claims) == ["offline_access", "skriptor-admin"]


def test_own_client_roles_are_used():
    claims = {"resource_access": {settings.oidc_client_id: {"roles": ["skriptor-admin"]}}}
    assert roles_from_claims(claims) == ["skriptor-admin"]


def test_foreign_client_roles_are_ignored():
    # Full Scope Allowed: another client's same-named role lands in resource_access too.
    claims = {
        "realm_access": {"roles": ["skriptor-user"]},
        "resource_access": {
            "other-app": {"roles": ["skriptor-admin"]},
            "account": {"roles": ["manage-account"]},
        },
    }
    assert roles_from_claims(claims) == ["skriptor-user"]


def test_missing_claims_yield_no_roles():
    assert roles_from_claims({}) == []
