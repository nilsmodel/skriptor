# Backup sidecar (compose service pg-backup, profile: backup): pg_dump/pg_restore of
# the PostgreSQL image the stack runs, plus age (encryption) and the MinIO client
# (mcli) from Alpine. Keep FROM identical to the postgres/keycloak-db pins in
# docker-compose.yml: pg_dump must not be older than the server it dumps.
FROM postgres:17.11-alpine@sha256:b0f9560a2de083e2cc7382e75f808c7381a32852a7ec49117deedb300e552b24

# Alpine security updates the upstream image has not been rebuilt with yet, then the
# two tools. gosu only serves the postgres entrypoint, which this image never runs
# (and it is a Go binary built with an old toolchain), so it is removed.
RUN apk upgrade --no-cache \
    && apk add --no-cache age minio-client \
    && rm -f /usr/local/bin/gosu

COPY --chmod=0755 skriptor-backup.sh /usr/local/bin/skriptor-backup
COPY --chmod=0755 restore-probe.sh /usr/local/bin/restore-probe

# Not the postgres entrypoint: run the backup loop directly. The base image stops
# with SIGINT (fast shutdown of the server); the loop is stopped like any service.
ENTRYPOINT []
CMD ["skriptor-backup", "run"]
STOPSIGNAL SIGTERM
