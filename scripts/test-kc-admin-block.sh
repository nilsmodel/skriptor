#!/usr/bin/env bash
# Regression test for the Keycloak admin block in both Caddyfiles: the admin
# console/API and the master realm must stay unreachable for clients outside
# KC_ADMIN_ALLOW, also via ';' path parameters (Keycloak < 26.8 drops them).
# A stub upstream stands in for Keycloak and marks every response it serves.
#
# Usage: scripts/test-kc-admin-block.sh [caddy-image]   (default: pin from docker-compose.yml)
# Needs docker and curl; run from the repository root.
set -euo pipefail

# A here-string, not a pipe: grep -m1 can exit while compose still writes, and
# compose then dies of SIGPIPE, which docker reports as exit 255.
img="${1:-$(grep -m1 -E '(^|/)caddy(:[^@/]+)?@sha256:' <<<"$(docker compose config --images)")}"
net="kcblock-$$"
fail=0

# shellcheck disable=SC2329  # invoked via trap
cleanup() {
	docker rm -f "$net-stub" "$net-caddy" >/dev/null 2>&1 || true
	docker network rm "$net" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker network create "$net" >/dev/null
docker run -d --name "$net-stub" --network "$net" --network-alias keycloak "$img" \
	caddy respond --listen :8080 --header "X-Stub: hit" stub >/dev/null

# run_case <port> <host> <path> <expect>   expect: proxied | <HTTP status from Caddy>
run_case() {
	local port="$1" host="$2" path="$3" expect="$4" out code hit
	out="$(curl -sk --path-as-is -o /dev/null -D - --resolve "$host:$port:127.0.0.1" "https://$host:$port$path" | tr -d '\r')"
	code="$(printf '%s\n' "$out" | awk 'NR==1{print $2}')"
	hit="$(printf '%s\n' "$out" | grep -ci '^x-stub: hit' || true)"
	if [ "$expect" = proxied ]; then
		[ "$hit" -ge 1 ] && return 0
	else
		[ "$hit" -eq 0 ] && [ "$code" = "$expect" ] && return 0
	fi
	echo "FAIL $host$path: expected $expect, got $code (stub hit: $hit)"
	fail=1
}

start_caddy() {  # <caddyfile> <KC_ADMIN_ALLOW>
	docker rm -f "$net-caddy" >/dev/null 2>&1 || true
	docker run -d --name "$net-caddy" --network "$net" -p 127.0.0.1::443 \
		-e BASE_SEG=whisperx -e APP_HOSTNAME=app.localhost -e AUTH_HOSTNAME=auth.localhost \
		-e KC_ADMIN_ALLOW="$2" --tmpfs /data --tmpfs /config \
		-v "$PWD/caddy/$1:/etc/caddy/Caddyfile:ro" "$img" >/dev/null
	local port
	for _ in $(seq 1 30); do
		port="$(docker port "$net-caddy" 443/tcp 2>/dev/null | head -1 | sed 's/.*://')"
		[ -n "$port" ] && curl -sk -o /dev/null --resolve "x:$port:127.0.0.1" "https://x:$port/" && break
		sleep 1
	done
	echo "$port"
}

# Clients outside KC_ADMIN_ALLOW (192.0.2.1/32 is TEST-NET, never the test client).
port="$(start_caddy Caddyfile.subpath 192.0.2.1/32)"
for c in \
	"/whisperx/auth/realms/skriptor/.well-known/openid-configuration proxied" \
	"/whisperx/auth/realms/master/.well-known/openid-configuration 403" \
	"/whisperx/auth/admin/master/console/ 403" \
	"/whisperx/auth/realms/master;x/.well-known/openid-configuration 400" \
	"/whisperx/auth/realms;x/master/.well-known/openid-configuration 400" \
	"/whisperx/auth/admin;x/realms 400"; do
	read -r path expect <<<"$c"
	run_case "$port" app.localhost "$path" "$expect"
done

port="$(start_caddy Caddyfile 192.0.2.1/32)"
for c in \
	"/realms/skriptor/.well-known/openid-configuration proxied" \
	"/realms/master/.well-known/openid-configuration 403" \
	"/admin/master/console/ 403" \
	"/realms/master;x/.well-known/openid-configuration 400" \
	"/realms;x/master/.well-known/openid-configuration 400" \
	"/admin;x/realms 400"; do
	read -r path expect <<<"$c"
	run_case "$port" auth.localhost "$path" "$expect"
done

# Clients inside KC_ADMIN_ALLOW still reach the admin console and the master realm.
port="$(start_caddy Caddyfile.subpath 0.0.0.0/0)"
run_case "$port" app.localhost /whisperx/auth/admin/master/console/ proxied
run_case "$port" app.localhost /whisperx/auth/realms/master/.well-known/openid-configuration proxied
port="$(start_caddy Caddyfile 0.0.0.0/0)"
run_case "$port" auth.localhost /admin/master/console/ proxied

[ "$fail" -eq 0 ] && echo "Keycloak admin block: all cases passed ($img)"
exit "$fail"
