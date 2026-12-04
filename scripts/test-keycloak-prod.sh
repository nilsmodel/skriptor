#!/usr/bin/env bash
# Smoke test for the bundled Keycloak in production mode (keycloak/Dockerfile,
# `kc.sh start --optimized`): builds the image for the multihost root path and
# for a subpath, starts it with its database in a throwaway compose project and
# checks production mode, health, issuer and the login page with its assets.
# An image started with a different KC_HTTP_RELATIVE_PATH than it was built
# for must refuse to start.
#
# Usage: scripts/test-keycloak-prod.sh   (needs docker; run from the repository root)
# The project runs from a temporary directory with throwaway secrets: it never
# reads .env or secrets/ and never touches the containers or volumes of the stack.
set -euo pipefail

repo="$PWD"
tmp="$(mktemp -d)"
proj="kcprod-$$"
fail=0

dc() {
	docker compose -p "$proj" --project-directory "$tmp" -f "$repo/docker-compose.yml" \
		--profile keycloak "$@"
}
# shellcheck disable=SC2329  # invoked via trap
cleanup() {
	dc down -v --rmi local >/dev/null 2>&1 || true
	rm -rf "$tmp"
}
trap cleanup EXIT

cp -R keycloak "$tmp/keycloak"
mkdir -p "$tmp/secrets"
for s in app_secret_key postgres_password redis_password minio_access_key minio_secret_key \
	oidc_client_secret hf_token bootstrap_admin_password keycloak_admin_password \
	kc_db_password keycloak_demo_password; do
	od -An -N16 -tx1 /dev/urandom | tr -d ' \n' >"$tmp/secrets/$s"
done
chmod 0644 "$tmp"/secrets/*  # read by non-root containers, as with scripts/gen-secrets.sh

# get <path>: one request to Keycloak's HTTP port from inside its container, with
# the X-Forwarded-Proto Caddy sends; prints status line, headers and body.
get() {
	dc exec -T keycloak bash -c 'exec 3<>/dev/tcp/localhost/8080 &&
		printf "GET %s HTTP/1.1\r\nHost: keycloak:8080\r\nX-Forwarded-Proto: https\r\nConnection: close\r\n\r\n" "$1" >&3 &&
		cat <&3' get "$1"
}

# run_case <KC_RELATIVE_PATH> <KC_HOSTNAME_URL>
run_case() {
	local rel="$1" url="$2" p="${1%/}" bad=0 out css
	export KC_RELATIVE_PATH="$rel" KC_HOSTNAME_URL="$url"
	if ! dc up -d --build --wait --wait-timeout 300 keycloak; then
		echo "FAIL $rel: keycloak did not become healthy"
		dc logs --no-color --tail 40 keycloak || true
		fail=1
		return 0
	fi
	out="$(dc logs --no-color keycloak)"
	if ! grep -q 'Profile prod activated' <<<"$out" || grep -q 'development mode' <<<"$out"; then
		echo "FAIL $rel: Keycloak is not running in production mode"
		bad=1
	fi
	# Health is ready before the bootstrap of a first start (schema, realm import)
	# ends; until then Keycloak answers 503.
	for _ in $(seq 1 60); do
		out="$(get "$p/realms/skriptor/.well-known/openid-configuration" || true)"
		grep -q '^HTTP/1.1 503' <<<"$out" || break
		sleep 2
	done
	if ! grep -q "\"issuer\":\"$url/realms/skriptor\"" <<<"$out"; then
		echo "FAIL $rel: issuer is not $url/realms/skriptor"
		bad=1
	fi
	# Login page of the imported client (PKCE is mandatory, any S256 challenge will do).
	out="$(get "$p/realms/skriptor/protocol/openid-connect/auth?client_id=skriptor&response_type=code&scope=openid&redirect_uri=https%3A%2F%2Fapp.localhost%2Fapi%2Fauth%2Foidc%2Fcallback&code_challenge=E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM&code_challenge_method=S256" || true)"
	css="$(grep -oE "$p/resources/[^\"?]+\.css" <<<"$out" | awk 'NR==1' || true)"
	if ! grep -q '^HTTP/1.1 200' <<<"$out" || [ -z "$css" ] ||
		! grep -q '^HTTP/1.1 200' <<<"$(get "$css" || true)"; then
		echo "FAIL $rel: login page or its assets not served under ${p:-/}"
		bad=1
	fi
	if [ "$bad" -eq 0 ]; then echo "ok   $rel ($url)"; else fail=1; fi
}

run_case / https://auth.localhost
run_case /whisperx/auth https://app.localhost/whisperx/auth

# The image now carries /whisperx/auth: starting it for / without a rebuild must fail.
if out="$(docker run --rm -e KC_HTTP_RELATIVE_PATH=/ "$proj-keycloak" start --optimized 2>&1)"; then
	echo "FAIL: Keycloak started although KC_HTTP_RELATIVE_PATH differs from the image"
	fail=1
elif ! grep -q 'build time options have values that differ' <<<"$out"; then
	echo "FAIL: unexpected error on a KC_HTTP_RELATIVE_PATH mismatch: $out"
	fail=1
else
	echo "ok   relative path mismatch refused"
fi

[ "$fail" -eq 0 ] && echo "Keycloak production mode: all cases passed"
exit "$fail"
