# Backup sidecar (compose service pg-backup, profile: backup): pg_dump/pg_restore of
# the PostgreSQL image the stack runs, plus age (encryption) and the MinIO client
# (mcli) from Alpine. Keep FROM identical to the postgres/keycloak-db pins in
# docker-compose.yml: pg_dump must not be older than the server it dumps.
FROM postgres:17.12-alpine@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73

# Alpine security updates the upstream image has not been rebuilt with yet, then the
# two tools. gosu only serves the postgres entrypoint, which this image never runs
# (and it is a Go binary built with an old toolchain), so it is removed. A new value
# of OS_UPGRADE_CACHE_BUST runs this layer again instead of reusing a cached one
# (CI: the run ID; compose: .env, default 0; docs/OPERATIONS.md,
# "Sicherheitsupdates beim Neubau").
ARG OS_UPGRADE_CACHE_BUST=0
RUN echo "OS upgrade ${OS_UPGRADE_CACHE_BUST}" \
    && apk upgrade --no-cache \
    && apk add --no-cache age minio-client \
    && rm -f /usr/local/bin/gosu

COPY --chmod=0755 skriptor-backup.sh /usr/local/bin/skriptor-backup
COPY --chmod=0755 restore-probe.sh /usr/local/bin/restore-probe

# Not the postgres entrypoint: run the backup loop directly. The base image stops
# with SIGINT (fast shutdown of the server); the loop is stopped like any service.
# No USER on purpose: root with DAC_OVERRIDE as its only capability writes the
# operator-owned ./backups and reads the erasure journal (uid 10001, 0640); a non-root
# user gets no effective capabilities (docs/OPERATIONS.md, "Container-Härtung").
# nosemgrep: dockerfile.security.missing-user-entrypoint.missing-user-entrypoint
ENTRYPOINT []
# nosemgrep: dockerfile.security.missing-user.missing-user
CMD ["skriptor-backup", "run"]
STOPSIGNAL SIGTERM
