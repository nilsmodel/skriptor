#!/usr/bin/env bash
# Generate local secrets into ./secrets/ (idempotent — never overwrites).
# Each file is mounted read-only into the relevant container as a Docker secret.
set -euo pipefail

cd "$(dirname "$0")/.."
mkdir -p secrets
# The directory is owner-only (700) so other host users cannot read the secrets.
# The files themselves are world-readable (644) on purpose: Docker bind-mounts
# them into containers that run as a NON-root user (uid 10001), which on native
# Linux can only read them via the world-read bit. The 700 dir still blocks other
# host users, so this is not a host-side exposure. Do NOT tighten the files to 600
# — that makes the app fail with "error getting value ... from SecretsSettingsSource".
chmod 700 secrets

gen() {  # gen <name> <generator-cmd>
  local name="$1"; shift
  local path="secrets/${name}"
  if [[ -f "${path}" ]]; then
    echo "  keep    ${path}"
  else
    printf '%s' "$("$@")" > "${path}"
    chmod 644 "${path}"
    echo "  created ${path}"
  fi
}

rand_hex()    { openssl rand -hex "${1:-32}"; }
rand_b64()    { openssl rand -base64 "${1:-48}" | tr -d '\n'; }

echo "Generating secrets in ./secrets/ ..."

gen app_secret_key           rand_b64 48
gen postgres_password        rand_hex 32
gen redis_password           rand_hex 32
gen minio_access_key         rand_hex 8
gen minio_secret_key         rand_hex 24
gen kc_db_password           rand_hex 32
gen keycloak_admin_password  rand_hex 18
gen bootstrap_admin_password rand_hex 18

# Dev OIDC client secret — MUST match keycloak/realm-skriptor.json.
# For an external (prod) Keycloak, overwrite this file with that client's secret.
# ENVIRONMENT=prod with OIDC_ENABLED=true refuses to start while it holds this value.
if [[ ! -f secrets/oidc_client_secret ]]; then
  printf '%s' 'dev-whisperx-oidc-secret-please-change' > secrets/oidc_client_secret
  chmod 644 secrets/oidc_client_secret
  echo "  created secrets/oidc_client_secret (dev default — replace/rotate it before prod)"
else
  echo "  keep    secrets/oidc_client_secret"
fi

# HuggingFace token — optional, only needed for speaker diarization. Empty by default.
if [[ ! -f secrets/hf_token ]]; then
  : > secrets/hf_token
  chmod 644 secrets/hf_token
  echo "  created secrets/hf_token (empty — set it to enable diarization)"
else
  echo "  keep    secrets/hf_token"
fi

echo
echo "Done. Initial credentials (also stored in ./secrets/):"
echo "  Keycloak admin password : $(cat secrets/keycloak_admin_password)"
echo "  Bootstrap admin password: $(cat secrets/bootstrap_admin_password)"
echo
echo "The bootstrap admin must change this password on first login."
