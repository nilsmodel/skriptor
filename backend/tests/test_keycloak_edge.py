"""Keycloak edge hardening — static guards for the realm and both Caddyfiles."""

import json
import pathlib

import pytest

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]


def test_realm_brute_force_protection():
    realm = json.loads((REPO / "keycloak" / "realm-skriptor.json").read_text())
    assert realm["bruteForceProtected"] is True
    assert realm["permanentLockout"] is False  # temporary lockout only (no lockout-DoS)
    assert 3 <= realm["failureFactor"] <= 10


def test_caddyfiles_restrict_keycloak_admin_and_master_realm():
    for name in ("Caddyfile", "Caddyfile.subpath"):
        text = (REPO / "caddy" / name).read_text()
        assert "not client_ip {$KC_ADMIN_ALLOW:private_ranges}" in text, name
        assert "/admin/*" in text and "/realms/master/*" in text, name
        assert "respond @kc_admin 403" in text, name


def test_subpath_caddy_trusts_outer_proxy_for_client_ip():
    # Without trusted_proxies, client_ip is the outer proxy's (private) address,
    # which would turn the admin allowlist into a no-op behind the proxy.
    text = (REPO / "caddy" / "Caddyfile.subpath").read_text()
    assert "trusted_proxies static {$TRUSTED_PROXIES:private_ranges}" in text
