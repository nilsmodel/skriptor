"""Bundled Keycloak realm + scripts/patch-keycloak-realm.py — no published credentials."""

import importlib.util
import json
import pathlib
import sys

import pytest

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]
REALM = REPO / "keycloak" / "realm-skriptor.json"
SCRIPT = REPO / "scripts" / "patch-keycloak-realm.py"


def _client(realm: dict) -> dict:
    return next(c for c in realm["clients"] if c["clientId"] == "skriptor")


def _run_script(monkeypatch, *argv: str) -> None:
    spec = importlib.util.spec_from_file_location("patch_keycloak_realm", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(sys, "argv", ["patch-keycloak-realm.py", *argv])
    mod.main()


def test_bundled_realm_has_only_placeholders():
    realm = json.loads(REALM.read_text())
    assert _client(realm)["secret"] == "${SKRIPTOR_OIDC_CLIENT_SECRET}"
    for user in realm.get("users", []):
        for cred in user.get("credentials", []):
            assert cred["value"] == "${SKRIPTOR_DEMO_PASSWORD}"


def test_patch_script_derives_deploy_realm(tmp_path, monkeypatch):
    secret = tmp_path / "secrets" / "oidc_client_secret"
    out = tmp_path / "realm.local.json"
    args = (
        "--public-url",
        "https://host.example/skriptor/",
        "--src",
        str(REALM),
        "--out",
        str(out),
        "--secret-file",
        str(secret),
    )
    _run_script(monkeypatch, *args)

    realm = json.loads(out.read_text())
    client = _client(realm)
    assert client["redirectUris"] == ["https://host.example/skriptor/api/auth/oidc/callback"]
    assert client["webOrigins"] == ["https://host.example"]
    assert client["secret"] == "${SKRIPTOR_OIDC_CLIENT_SECRET}"  # no secret in the file
    # The role scope of the bundled realm carries over unchanged.
    assert client["fullScopeAllowed"] is False
    assert realm["scopeMappings"] == json.loads(REALM.read_text())["scopeMappings"]
    assert not realm.get("users")  # demo users stripped by default
    assert out.stat().st_mode & 0o777 == 0o644
    first = secret.read_text()
    assert len(first) == 64 and secret.stat().st_mode & 0o777 == 0o644

    _run_script(monkeypatch, *args)  # idempotent: a strong secret is kept
    assert secret.read_text() == first


def test_patch_script_keeps_demo_users_on_request(tmp_path, monkeypatch):
    out = tmp_path / "realm.local.json"
    _run_script(
        monkeypatch,
        "--public-url",
        "https://host.example/skriptor",
        "--src",
        str(REALM),
        "--out",
        str(out),
        "--secret-file",
        str(tmp_path / "oidc_client_secret"),
        "--keep-demo-users",
    )
    users = {u["username"]: u for u in json.loads(out.read_text())["users"]}
    assert set(users) == {"sso-admin", "sso-user"}
    for user in users.values():
        # The demo password (filled in at import) stays their SSO password: no forced
        # change, and still no credential in the generated file.
        assert not user.get("requiredActions")
        assert all(c["value"] == "${SKRIPTOR_DEMO_PASSWORD}" for c in user["credentials"])
        assert not any(c.get("temporary") for c in user["credentials"])


def test_patch_script_rotates_published_dev_secret(tmp_path, monkeypatch):
    secret = tmp_path / "oidc_client_secret"
    secret.write_text("dev-whisperx-oidc-secret-please-change")
    _run_script(
        monkeypatch,
        "--public-url",
        "https://host.example",
        "--src",
        str(REALM),
        "--out",
        str(tmp_path / "r.json"),
        "--secret-file",
        str(secret),
    )
    assert secret.read_text() != "dev-whisperx-oidc-secret-please-change"
