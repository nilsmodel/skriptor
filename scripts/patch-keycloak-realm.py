#!/usr/bin/env python3
"""
patch-keycloak-realm.py — derive a deploy-specific realm from the bundled one.

Run from the repository root BEFORE the first `docker compose up` with the
`keycloak` profile (Keycloak imports a realm only into an EMPTY database; an
existing realm is never updated by --import-realm):

    python3 scripts/patch-keycloak-realm.py --public-url https://your-host.example/skriptor

then set  KEYCLOAK_REALM_FILE=./keycloak/realm-skriptor.local.json  in .env.

What it does (idempotent, stdlib only):
  1. Replaces the localhost redirect URIs / web origins / post-logout URIs of the
     `skriptor` client with the ones for --public-url (= APP_PUBLIC_URL).
  2. Makes sure --secret-file holds a strong random OIDC client secret (an
     existing strong one is kept). The realm keeps the ${SKRIPTOR_OIDC_CLIENT_SECRET}
     placeholder, which the keycloak service fills from that file at import, so
     the generated realm itself contains no secret.
  3. Removes the demo users sso-admin / sso-user. --keep-demo-users keeps them
     with the generated demo password, marked temporary (change on first login).
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit

CLIENT_ID = "skriptor"
SECRET_PLACEHOLDER = "${SKRIPTOR_OIDC_CLIENT_SECRET}"  # noqa: S105 — placeholder, not a secret
DEMO_USERS = ("sso-admin", "sso-user")
# Values that were published in the repository — never accept them as a secret.
KNOWN_SECRETS = {"", "dev-whisperx-oidc-secret-please-change"}


def die(msg: str) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def dotenv_value(path: Path, key: str) -> str:
    if not path.exists():
        return ""
    for line in path.read_text().splitlines():
        name, sep, val = line.strip().partition("=")
        if sep and name.strip() == key:
            return val.split("#", 1)[0].strip().strip("\"'")
    return ""


def ensure_secret(path: Path) -> None:
    current = path.read_text().strip() if path.exists() else ""
    if current not in KNOWN_SECRETS:
        print(f"  keep    {path}")
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(secrets.token_hex(32))  # hex: substituted into realm JSON
    # 0644 on purpose: bind-mounted into non-root containers; the 0700 secrets/
    # dir keeps other host users out. See scripts/gen-secrets.sh.
    os.chmod(path, 0o644)
    print(f"  created {path} (random)")
    if current:
        print("  NOTE    if Keycloak already imported the realm, set the same secret on")
        print("          the client there too (admin console or kcadm.sh), else invalid_client.")


def main() -> None:
    ap = argparse.ArgumentParser(description="Derive a deploy-specific Keycloak realm.")
    ap.add_argument("--public-url", help="app URL incl. subpath (default: APP_PUBLIC_URL, .env)")
    ap.add_argument("--src", type=Path, default=Path("keycloak/realm-skriptor.json"))
    ap.add_argument("--out", type=Path, default=Path("keycloak/realm-skriptor.local.json"))
    ap.add_argument("--secret-file", type=Path, default=Path("secrets/oidc_client_secret"))
    ap.add_argument(
        "--keep-demo-users",
        action="store_true",
        help="keep sso-admin/sso-user (temporary password from the demo secret)",
    )
    args = ap.parse_args()

    public_url = (args.public_url or dotenv_value(Path(".env"), "APP_PUBLIC_URL")).rstrip("/")
    sp = urlsplit(public_url)
    if sp.scheme != "https" or not sp.netloc:
        die(f"need an absolute https URL via --public-url or APP_PUBLIC_URL, got {public_url!r}")
    if not args.src.exists():
        die(f"{args.src} not found — run this from the repository root.")

    realm = json.loads(args.src.read_text())
    client = next((c for c in realm.get("clients", []) if c.get("clientId") == CLIENT_ID), None)
    if client is None:
        die(f"client {CLIENT_ID!r} not found in {args.src}.")

    client["redirectUris"] = [f"{public_url}/api/auth/oidc/callback"]
    client["webOrigins"] = [f"{sp.scheme}://{sp.netloc}"]
    client.setdefault("attributes", {})["post.logout.redirect.uris"] = (
        f"{public_url}##{public_url}/*"
    )
    client["secret"] = SECRET_PLACEHOLDER
    ensure_secret(args.secret_file)

    users = realm.get("users", [])
    if args.keep_demo_users:
        for user in users:
            for cred in user.get("credentials", []):
                cred["temporary"] = True
    else:
        realm["users"] = [u for u in users if u.get("username") not in DEMO_USERS]

    args.out.write_text(json.dumps(realm, indent=2, ensure_ascii=False) + "\n")
    os.chmod(args.out, 0o644)  # read by Keycloak via bind mount; holds no secret
    print(f"Wrote {args.out} for {public_url}")
    print("Next: point KEYCLOAK_REALM_FILE in .env at this file, then docker compose up -d")


if __name__ == "__main__":
    main()
