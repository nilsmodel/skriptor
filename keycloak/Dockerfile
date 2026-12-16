# Bundled Keycloak (compose profile `keycloak`), pre-built for production mode:
# the build-time options below are baked into the image once, and the container
# runs `kc.sh start --optimized`. Keycloak refuses to start when a build-time
# option differs at runtime, e.g. after changing KC_RELATIVE_PATH in .env
# without `docker compose build keycloak`.
#
# A Keycloak upgrade migrates the keycloak-db schema irreversibly on first
# start; back up before (docs/OPERATIONS.md). Dependabot bumps tag and digest.
FROM quay.io/keycloak/keycloak:26.8.2-4@sha256:b12c63c23040beff917078db3d32acfefae21383dc96362cd4b47dd7a9e3ec43

# Path Keycloak serves under: / (multihost) or e.g. /whisperx/auth (subpath).
# docker-compose.yml passes KC_RELATIVE_PATH here and again at runtime.
ARG KC_HTTP_RELATIVE_PATH=/
# The management port (9000, health) would inherit the relative path; keep it
# at /health/* so the compose healthcheck also passes in subpath mode.
ENV KC_DB=postgres \
    KC_HEALTH_ENABLED=true \
    KC_HTTP_RELATIVE_PATH=${KC_HTTP_RELATIVE_PATH} \
    KC_HTTP_MANAGEMENT_RELATIVE_PATH=/

RUN /opt/keycloak/bin/kc.sh build
