#!/usr/bin/env bash
# Regression test for the S3 site in caddy/Caddyfile (multihost): MinIO's own
# API under /minio/ (admin, health, metrics) must stay unreachable, also through
# case, encoding and dot-segment variants, while object paths are still proxied.
# A stub upstream stands in for MinIO and marks every response it serves.
#
# Usage: scripts/test-s3-minio-block.sh [caddy-image]   (default: pin from docker-compose.yml)
# Needs docker and curl; run from the repository root.
set -euo pipefail

img="${1:-$(docker compose config --images | grep -m1 -E '(^|/)caddy(:[^@/]+)?@sha256:')}"
net="s3block-$$"
host=s3.localhost
fail=0

# shellcheck disable=SC2329  # invoked via trap
cleanup() {
	docker rm -f "$net-stub" "$net-caddy" >/dev/null 2>&1 || true
	docker network rm "$net" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker network create "$net" >/dev/null
docker run -d --name "$net-stub" --network "$net" --network-alias minio "$img" \
	caddy respond --listen :9000 --header "X-Stub: hit" stub >/dev/null
docker run -d --name "$net-caddy" --network "$net" -p 127.0.0.1::443 \
	-e S3_HOSTNAME="$host" --tmpfs /data --tmpfs /config \
	-v "$PWD/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" "$img" >/dev/null
port=
for _ in $(seq 1 30); do
	port="$(docker port "$net-caddy" 443/tcp 2>/dev/null | head -1 | sed 's/.*://')"
	[ -n "$port" ] && curl -sk -o /dev/null --resolve "$host:$port:127.0.0.1" "https://$host:$port/uploads/" && break
	sleep 1
done

# run_case <path> <expect>   expect: proxied | <HTTP status from Caddy>
run_case() {
	local path="$1" expect="$2" out code hit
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

for c in \
	"/minio 403" \
	"/minio/ 403" \
	"/minio/health/live 403" \
	"/minio/admin/v3/info 403" \
	"/minio/v2/metrics/cluster 403" \
	"/MINIO/health/live 403" \
	"//minio/health/live 403" \
	"/%6Dinio/health/live 403" \
	"/./minio/health/live 403" \
	"/uploads/../minio/health/live 403" \
	"/minio%2Fhealth%2Flive 403" \
	"/uploads/u/j/source.wav proxied" \
	"/transcripts/u/j/result.txt proxied" \
	"/minio-data/x proxied" \
	"/miniox proxied" \
	"/ proxied"; do
	read -r path expect <<<"$c"
	run_case "$path" "$expect"
done

[ "$fail" -eq 0 ] && echo "MinIO API block on the S3 site: all cases passed ($img)"
exit "$fail"
