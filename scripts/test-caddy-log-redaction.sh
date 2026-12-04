#!/usr/bin/env bash
# Regression test for the log policy in both Caddyfiles: query strings, request and
# response headers and full client IPs must not reach Caddy's logs, neither the
# access log nor handler-error lines. A stub stands in for the api and answers with a
# redirect whose Location carries the secret (like an OIDC callback); Keycloak and
# MinIO stay absent, so their routes fail with 502 and write handler-error lines.
#
# Usage: scripts/test-caddy-log-redaction.sh [caddy-image]   (default: pin from docker-compose.yml)
# Needs docker and curl; run from the repository root.
set -euo pipefail

img="${1:-$(grep -m1 -E '(^|/)caddy(:[^@/]+)?@sha256:' <<<"$(docker compose config --images)")}"
net="caddylog-$$"
secret="s3cr3t-$$" # must never appear in a log line
fail=0

# shellcheck disable=SC2329  # invoked via trap
cleanup() {
	docker rm -f "$net-api" "$net-caddy" >/dev/null 2>&1 || true
	docker network rm "$net" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker network create "$net" >/dev/null
docker run -d --name "$net-api" --network "$net" --network-alias api "$img" \
	caddy respond --listen :8000 --status 302 \
	--header "Location: https://app.localhost/api/auth/oidc/callback?code=$secret&state=$secret" >/dev/null

start_caddy() { # <caddyfile>
	docker rm -f "$net-caddy" >/dev/null 2>&1 || true
	docker run -d --name "$net-caddy" --network "$net" -p 127.0.0.1::443 \
		-e BASE_SEG=whisperx -e APP_HOSTNAME=app.localhost -e AUTH_HOSTNAME=auth.localhost \
		-e S3_HOSTNAME=s3.localhost --tmpfs /data --tmpfs /config \
		-v "$PWD/caddy/$1:/etc/caddy/Caddyfile:ro" "$img" >/dev/null
	local port
	for _ in $(seq 1 30); do
		port="$(docker port "$net-caddy" 443/tcp 2>/dev/null | head -1 | sed 's/.*://')"
		[ -n "$port" ] && curl -sk -o /dev/null --resolve "app.localhost:$port:127.0.0.1" \
			"https://app.localhost:$port/" && break
		sleep 1
	done
	echo "$port"
}

# req <port> <host> <path> [curl args...]   secret-bearing headers on every request
req() {
	local port="$1" host="$2" path="$3"
	shift 3
	curl -sk -o /dev/null --path-as-is --resolve "$host:$port:127.0.0.1" \
		-H "X-CSRF-Token: $secret" -H "Cookie: sid=$secret" \
		-H "Referer: https://$host/jobs?q=$secret" "$@" "https://$host:$port$path" || true
}

# check <label> <min access lines>   asserts on the logs of the running Caddy (kept in $logs)
logs=""
check() {
	local label="$1" want="$2"
	for _ in $(seq 1 10); do # access lines are written after the response
		logs="$(docker logs "$net-caddy" 2>&1)"
		[ "$(grep -c '"logger":"http.log.access"' <<<"$logs")" -ge "$want" ] && break
		sleep 1
	done
	if grep -F -- "$secret" <<<"$logs"; then
		echo "FAIL $label: secret in the Caddy log (lines above)"
		fail=1
	fi
	for s in '"logger":"http.log.access"' '"logger":"http.log.error"' '?REDACTED'; do
		grep -qF -- "$s" <<<"$logs" || { echo "FAIL $label: no $s in the Caddy log"; fail=1; }
	done
	# Client IPs only as network prefix (/24 by default).
	if grep -oE '"(remote|client)_ip":"[0-9.]+"' <<<"$logs" | grep -vE '\.0"$'; then
		echo "FAIL $label: full IPv4 address in the Caddy log (above)"
		fail=1
	fi
	if grep -v '^{' <<<"$logs"; then
		echo "FAIL $label: non-JSON line in the Caddy log (above)"
		fail=1
	fi
}

port="$(start_caddy Caddyfile)"
req "$port" app.localhost "/api/auth/oidc/callback?code=$secret&state=$secret"
req "$port" auth.localhost "/realms/skriptor/protocol/openid-connect/auth?state=$secret"
req "$port" s3.localhost "/uploads/u/x/source.wav?X-Amz-Signature=$secret"
check Caddyfile 4

port="$(start_caddy Caddyfile.subpath)"
req "$port" app.localhost "/whisperx/api/uploads/blob?key=uploads/$secret/source.wav" \
	-X PUT -H "X-Forwarded-For: 198.51.100.77"
req "$port" app.localhost "/whisperx/auth/realms/skriptor/protocol/openid-connect/auth?code=$secret"
check Caddyfile.subpath 3
# The client IP resolved from the trusted outer proxy's X-Forwarded-For is masked too.
if ! grep -qF '"client_ip":"198.51.100.0"' <<<"$logs" || grep -qF '198.51.100.77' <<<"$logs"; then
	echo "FAIL Caddyfile.subpath: X-Forwarded-For client IP not logged as 198.51.100.0"
	fail=1
fi

[ "$fail" -eq 0 ] && echo "Caddy log redaction: all cases passed ($img)"
exit "$fail"
