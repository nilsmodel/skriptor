#!/usr/bin/env bash
# Regression test for the S3 site in caddy/Caddyfile (multihost): MinIO's own
# API under /minio/ (admin, health, metrics) must stay unreachable, also through
# case, encoding and dot-segment variants, while object paths are still proxied.
# The request forms of MinIO's unfixed advisories must be refused as well
# (unsigned-trailer uploads, S3 Select) and MinIO's own X-Minio-* headers never
# reach it. A stub upstream stands in for MinIO: it marks every response it
# serves and echoes the MinIO headers it received.
#
# Usage: scripts/test-s3-minio-block.sh [caddy-image]   (default: pin from docker-compose.yml)
# Needs docker and curl; run from the repository root.
set -euo pipefail

# A here-string, not a pipe: grep -m1 can exit while compose still writes, and
# compose then dies of SIGPIPE, which docker reports as exit 255.
img="${1:-$(grep -m1 -E '(^|/)caddy(:[^@/]+)?@sha256:' <<<"$(docker compose config --images)")}"
net="s3block-$$"
host=s3.localhost
fail=0

# shellcheck disable=SC2329  # invoked via trap
cleanup() {
	docker rm -f "$net-stub" "$net-caddy" >/dev/null 2>&1 || true
	docker network rm "$net" >/dev/null 2>&1 || true
}
trap cleanup EXIT

stub_cfg=':9000 {
	header X-Stub hit
	header X-Stub-Minio "{http.request.header.X-Minio-Source-Replication-Request}{http.request.header.X-Minio-Replication-Server-Side-Encryption-Sealed-Key}"
	respond stub
}'
docker network create "$net" >/dev/null
docker run -d --name "$net-stub" --network "$net" --network-alias minio -e STUB_CFG="$stub_cfg" "$img" \
	sh -c 'printf "%s\n" "$STUB_CFG" >/tmp/Caddyfile && exec caddy run --config /tmp/Caddyfile --adapter caddyfile' >/dev/null
docker run -d --name "$net-caddy" --network "$net" -p 127.0.0.1::443 \
	-e S3_HOSTNAME="$host" --tmpfs /data --tmpfs /config \
	-v "$PWD/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" "$img" >/dev/null
port=
for _ in $(seq 1 30); do
	port="$(docker port "$net-caddy" 443/tcp 2>/dev/null | head -1 | sed 's/.*://')"
	# Ready once a request reaches the stub through Caddy.
	[ -n "$port" ] && [ "$(curl -sk -o /dev/null -D - --resolve "$host:$port:127.0.0.1" "https://$host:$port/uploads/" |
		grep -ci '^x-stub: hit' || true)" -ge 1 ] && break
	sleep 1
done

# run_case <path> <expect> [curl options]
#   expect: proxied (no MinIO header may arrive) | <HTTP status from Caddy>
run_case() {
	local path="$1" expect="$2" out code hit seen
	shift 2
	out="$(curl -sk --path-as-is -o /dev/null -D - --resolve "$host:$port:127.0.0.1" "$@" "https://$host:$port$path" | tr -d '\r')"
	code="$(printf '%s\n' "$out" | awk 'NR==1{print $2}')"
	hit="$(printf '%s\n' "$out" | grep -ci '^x-stub: hit' || true)"
	seen="$(printf '%s\n' "$out" | awk 'tolower($0) ~ /^x-stub-minio: ./ {print}')"
	if [ "$expect" = proxied ]; then
		[ "$hit" -ge 1 ] && [ -z "$seen" ] && return 0
	else
		[ "$hit" -eq 0 ] && [ "$code" = "$expect" ] && return 0
	fi
	echo "FAIL $* $host$path: expected $expect, got $code (stub hit: $hit${seen:+, $seen})"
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

# Unsigned-trailer uploads (GHSA-9c4q-hq6p-c237, GHSA-hv4r-mvr4-25vw), S3 Select
# (GHSA-h749-fxx7-pwpg), MinIO replication headers (GHSA-3rh2-v3gr-35p9).
put=(-X PUT --data-binary x)
trailer=STREAMING-UNSIGNED-PAYLOAD-TRAILER
run_case /uploads/u/j/source.wav 403 "${put[@]}" -H "X-Amz-Content-Sha256: $trailer" -H "Content-Encoding: aws-chunked"
run_case /uploads/u/j/source.wav 403 "${put[@]}" -H "x-amz-content-sha256: streaming-unsigned-payload-trailer"
run_case "/uploads/u/j/source.wav?X-Amz-Content-Sha256=$trailer" 403 "${put[@]}"
run_case "/uploads/u/j/source.wav?X-Amz-Content-Sha256=STREAMING%2DUNSIGNED-PAYLOAD-TRAILER" 403 "${put[@]}"
run_case "/transcripts/u/j/r.csv?select&select-type=2" 403 -X POST --data-binary x
run_case "/transcripts/u/j/r.csv?select-type=2" 403 -X POST --data-binary x
run_case "/transcripts/u/j/r.csv?select" 403 -X POST --data-binary x
run_case /uploads/u/j/source.wav proxied "${put[@]}" -H "X-Minio-Source-Replication-Request: true"
run_case /uploads/u/j/source.wav proxied "${put[@]}" -H "x-minio-replication-server-side-encryption-sealed-key: x"
# Presigned and signed uploads still pass.
run_case "/uploads/u/j/source.wav?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=0" proxied "${put[@]}"
run_case /uploads/u/j/source.wav proxied "${put[@]}" -H "X-Amz-Content-Sha256: UNSIGNED-PAYLOAD"
run_case /uploads/u/j/source.wav proxied "${put[@]}" -H "X-Amz-Content-Sha256: STREAMING-AWS4-HMAC-SHA256-PAYLOAD"
run_case "/transcripts/u/j/result.txt?response-content-disposition=attachment" proxied

[ "$fail" -eq 0 ] && echo "MinIO API block on the S3 site: all cases passed ($img)"
exit "$fail"
