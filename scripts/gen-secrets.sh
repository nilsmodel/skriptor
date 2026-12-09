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

created=" "  # the files this run created, space-separated
gen() {  # gen <name> <generator-cmd>
  local name="$1"; shift
  local path="secrets/${name}"
  if [[ -f "${path}" ]]; then
    echo "  keep    ${path}"
  else
    printf '%s' "$("$@")" > "${path}"
    chmod 644 "${path}"
    created+="${name} "
    echo "  created ${path}"
  fi
}

rand_hex()    { openssl rand -hex "${1:-32}"; }
rand_b64()    { openssl rand -base64 "${1:-48}" | tr -d '\n'; }

echo "Generating secrets in ./secrets/ ..."

gen app_secret_key           rand_b64 48
gen postgres_password        rand_hex 32
# Used only with POSTGRES_APP_USER (least-privilege role for api, maintenance and the
# workers; docs/OPERATIONS.md).
gen postgres_app_password    rand_hex 32
gen redis_password           rand_hex 32
# MinIO root credentials (only the minio and minio-init services mount them).
gen minio_access_key         rand_hex 8
gen minio_secret_key         rand_hex 24
# Bucket-scoped service user of api, migrate, maintenance and the workers;
# minio-init creates it on every `up`. Within MinIO's stated limits for user
# keys (access 3-20, secret 8-40 chars).
gen minio_app_access_key     rand_hex 8
gen minio_app_secret_key     rand_hex 20
gen kc_db_password           rand_hex 32
gen keycloak_admin_password  rand_hex 18
gen bootstrap_admin_password rand_hex 18

# OIDC client secret + password of the bundled demo users (sso-admin/sso-user).
# keycloak/realm-skriptor.json references both as ${...} placeholders that the
# keycloak service fills from these files on its first import, so they match.
# Hex only (substituted into JSON). For an external (prod) Keycloak, overwrite
# oidc_client_secret with that client's secret.
gen oidc_client_secret       rand_hex 32
gen keycloak_demo_password   rand_hex 12
if [[ "$(cat secrets/oidc_client_secret)" == 'dev-whisperx-oidc-secret-please-change' ]]; then
  echo "  WARN    secrets/oidc_client_secret holds the old public dev value — rotate it"
  echo "          (ENVIRONMENT=prod with OIDC_ENABLED=true refuses to start with it)"
fi

# Optional secrets, created empty: the HuggingFace token (speaker diarization) and
# the SMTP relay password. Each can be set here or in .env (HF_TOKEN, SMTP_PASSWORD);
# a non-empty .env value wins. Compose mounts the token into the workers only (with
# the token in this file the API needs DIARIZATION_ENABLED=true in .env) and the
# SMTP password into the workers and the API.
opt() {  # opt <name> <hint>
  local path="secrets/$1"
  if [[ -f "${path}" ]]; then
    echo "  keep    ${path}"
  else
    : > "${path}"
    chmod 644 "${path}"
    echo "  created ${path} (empty — $2)"
  fi
}
opt hf_token      "diarization: HF_TOKEN in .env, or the token here + DIARIZATION_ENABLED=true"
opt smtp_password "only for an SMTP relay with login (SMTP_USER)"

# A password is shown only by the run that created it. Updates run this script on
# live installations, and what it prints stays in terminal scrollback and CI logs:
# existing passwords are named by their file, never printed.
cred() {  # cred <label> <name> [<text before the value>]
  if [[ "${created}" == *" $2 "* ]]; then
    echo "  $1: ${3-}$(cat "secrets/$2")"
  else
    echo "  $1: kept in secrets/$2 (not shown)"
  fi
}

echo
echo "Done. Initial credentials (a password is shown only in the run that creates it):"
cred "Keycloak admin password " keycloak_admin_password
cred "Bootstrap admin password" bootstrap_admin_password
cred "Keycloak demo users     " keycloak_demo_password "sso-admin / sso-user, password "
if [[ "${created}" == *" bootstrap_admin_password "* ]]; then
  echo
  echo "The bootstrap admin must change this password on first login."
fi
