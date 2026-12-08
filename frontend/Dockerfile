# Multi-stage build for the React/Vite SPA. The final stage is a tiny image whose
# only job is to hold /app/dist; the compose `frontend` service copies it into the
# spa_dist volume that Caddy serves.
FROM node:22.23.5-alpine@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a AS build
ARG VITE_BASE_PATH=/
ENV VITE_BASE_PATH=${VITE_BASE_PATH}
WORKDIR /app
# Install exactly the tree pinned in package-lock.json (the one CI tests);
# `npm ci` fails instead of re-resolving when the lock is out of sync.
# --ignore-scripts: no dependency lifecycle scripts at build time. The lock's
# only install scripts are esbuild's postinstall (binary check + shim speed-up;
# its JS API, used by Vite, resolves @esbuild/<platform> itself) and fsevents
# (darwin-only, skipped on Linux).
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY . .
RUN npm run build

FROM alpine:3.24.4@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf
# Alpine security updates the upstream image has not been rebuilt with yet; the
# digest pins the base, this layer only upgrades installed packages. A new value
# of OS_UPGRADE_CACHE_BUST runs it again instead of reusing a cached layer (CI:
# the run ID; compose: .env, default 0; docs/OPERATIONS.md,
# "Sicherheitsupdates beim Neubau").
ARG OS_UPGRADE_CACHE_BUST=0
RUN echo "OS upgrade ${OS_UPGRADE_CACHE_BUST}" && apk upgrade --no-cache
WORKDIR /app
COPY --from=build /app/dist ./dist
# No USER on purpose: the one-shot compose job copies dist/ into the root-owned spa_dist
# volume, as root without capabilities on a read-only rootfs (docs/OPERATIONS.md,
# "Container-Härtung"); a non-root job could not clear that volume.
# nosemgrep: dockerfile.security.missing-user.missing-user
CMD ["sh", "-c", "echo built"]
