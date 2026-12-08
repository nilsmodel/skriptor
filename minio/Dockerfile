# MinIO server and client for the compose services minio and minio-init, from
# Alpine's packages of MinIO's last community release (RELEASE.2025-10-15T17-29-55Z,
# which fixes GHSA-jjjj-jwhf-8rgr). The upstream project is archived and its images
# (minio/minio, minio/mc) can no longer be pulled (docs/SECURITY.md, "MinIO ohne
# Upstream"). Alpine calls the client mcli; the mc link keeps minio-init and the
# commands in docs/OPERATIONS.md as they were.
FROM alpine:3.24.4@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf

# Alpine security updates the base image has not been rebuilt with yet, then MinIO.
# A new value of OS_UPGRADE_CACHE_BUST runs this layer again instead of reusing a
# cached one (CI: the run ID; compose: .env, default 0; docs/OPERATIONS.md,
# "Sicherheitsupdates beim Neubau").
ARG OS_UPGRADE_CACHE_BUST=0
RUN echo "OS upgrade ${OS_UPGRADE_CACHE_BUST}" \
    && apk upgrade --no-cache \
    && apk add --no-cache minio minio-client \
    && ln -s /usr/bin/mcli /usr/local/bin/mc \
    && minio --version && mc --version

# As in the former official image: no USER (compose starts the server as root, it
# owns /data), the S3 API on 9000, and the client config under /tmp, the only
# writable path of the read-only containers (`docker compose exec minio mc ...`).
# Compose replaces the command with its own start script, which reads the root
# credentials from the secrets.
ENV MC_CONFIG_DIR=/tmp/.mc
EXPOSE 9000
# Root by design until the miniodata volume moves to a non-root owner: the server owns
# /data, compose drops every capability (docs/SECURITY.md, "Bekannte Einschränkungen").
# nosemgrep: dockerfile.security.missing-user.missing-user
CMD ["minio", "server", "/data"]
