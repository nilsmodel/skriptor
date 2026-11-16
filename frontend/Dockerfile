# Multi-stage build for the React/Vite SPA. The final stage is a tiny image whose
# only job is to hold /app/dist; the compose `frontend` service copies it into the
# spa_dist volume that Caddy serves.
FROM node:22.23.4-alpine@sha256:0e1754758c2df4cfa3e68d59e2e1b7374bb7fd9ea6328eaaacf15cc934af8202 AS build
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
WORKDIR /app
COPY --from=build /app/dist ./dist
CMD ["sh", "-c", "echo built"]
