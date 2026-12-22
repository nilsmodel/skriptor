**English** · [Deutsch](de/OPERATIONS.md) · [Français](fr/OPERATIONS.md)

# Operations & production

Maintenance and incidents (draining the worker, rotating secrets, recovery, operating limits):
[RUNBOOKS.md](RUNBOOKS.md).

## Profiles

`COMPOSE_PROFILES` controls what runs (in `.env` or as an environment variable):

| Profile | Purpose |
|---|---|
| `cpu` | CPU worker (dev / Apple Silicon) |
| `gpu` | CUDA worker (DGX Spark) — see [GPU.md](GPU.md) |
| `keycloak` | bundled Keycloak for dev and tests, in production mode (+ its own Postgres) |
| `observability` | Prometheus (internal scrapes) |
| `backup` | encrypted backups: app DB, Keycloak DB, bucket `transcripts` (see "Backups") |

Core services (proxy, API, maintenance service `maintenance`, Postgres, Redis, MinIO) always run.

## External Keycloak in production

The bundled Keycloak is intended for dev and tests (one node, dev realm). In production, use a
hardened, external Keycloak:

1. **Omit** the `keycloak` profile.
2. Set in `.env`:
   ```
   OIDC_ISSUER=https://sso.example.com/realms/<realm>
   OIDC_INTERNAL_URL=https://sso.example.com/realms/<realm>   # if there is no internal backchannel: = issuer
   OIDC_CLIENT_ID=skriptor
   OIDC_ADMIN_ROLES=skriptor-admin
   ```
3. Store the client secret in `secrets/oidc_client_secret`.
4. **Keycloak client configuration** (admin checklist):
   - Confidential Client, Standard Flow on, Direct Access Grants off.
   - `pkce.code.challenge.method = S256`.
   - Redirect URI: `https://<app-domain>/api/auth/oidc/callback`
   - Post-logout redirect URI: `https://<app-domain>` (+ `/*`)
   - Web origin: `https://<app-domain>`
   - **Audience mapper** (adds `skriptor` as `aud` to the access token) — otherwise validation fails.
   - Create users with **"Email verified"** (or enable the Verify Email action): Skriptor
     only adopts verified addresses; otherwise the account gets `<sub>@sso.local`.
     `make create-admin` does not promote SSO accounts — admin privileges for SSO come from the Keycloak role.
   - Create and assign the realm roles `skriptor-admin`, `skriptor-user` (alternatively client roles
     **of the client `OIDC_CLIENT_ID`**; roles of the same name in other clients are ignored).
     The role of SSO accounts is taken from Keycloak at every sign-in and cannot be changed in
     the admin area. If only accounts with `skriptor-user` should be able to sign in:
     `OIDC_REQUIRED_ROLES=skriptor-user` (see "Only accounts with a specific role").
   - *Full Scope Allowed* off (deprecated as of Keycloak 26.8), and grant the realm roles (`skriptor-admin`,
     `skriptor-user`, any others from `OIDC_ADMIN_ROLES` and `OIDC_REQUIRED_ROLES`) via scope mapping:
     *Client scopes → `<Client>-dedicated` → Scope*; check with *Client scopes →
     Evaluate*. Client roles of this client itself need no mapping.
5. **Optional: SSO only** with `LOCAL_LOGIN_ENABLED=false` in `.env`, then
   `docker compose up -d api`. The sign-in page then shows only the SSO button,
   `POST /api/auth/login` responds with `403`, and open password sessions end at the next
   request. Before that, an SSO account with the admin role must have signed in once
   (`docker compose exec api python -m app.manage list-users` shows it as `admin keycloak`).
   Without `OIDC_ENABLED=true`, local sign-in stays on anyway, so that nobody locks themselves out
   (warning `local_login_kept_on` in the api log).
   The bootstrap admin and `make create-admin` work unchanged; the local accounts created this way,
   however, can only sign in again once local sign-in is on. Emergency access:
   set `LOCAL_LOGIN_ENABLED=true`, `docker compose up -d api`, then
   `make create-admin EMAIL=…`. The e-mail address of a local account (including `BOOTSTRAP_ADMIN_EMAIL`)
   must not be the verified address of an SSO account; otherwise Skriptor rejects that account's
   first SSO login.

## Subpath deployment behind an external Caddy (your-host.example/skriptor/)

For operation on the DGX Spark, the app runs **under a path** next to other
services on the same host (e.g. an existing web app on `/` and an API under
`/internal`). The external Caddy tunnels
`your-host.example/skriptor/*` to the Caddy of this stack. In this mode, all
components run under **one origin**; uploads/downloads go through the API (proxy mode),
so MinIO needs no route of its own.

> **You can choose the segment freely.** This section uses `/skriptor` throughout;
> other places (README, CHANGELOG) show `/whisperx` — both are only examples.
> What matters is that **`BASE_PATH`, `BASE_SEG`, `VITE_BASE_PATH`, `KC_RELATIVE_PATH`,
> `KC_HOSTNAME_URL`, `APP_PUBLIC_URL` and the `handle` blocks in the outer proxy use the same
> segment**. If you mix two values, you end up with a 404 or a white page.

**1. `.env` for subpath mode:**
```
COMPOSE_PROFILES=gpu                 # gpu on the Spark; locally cpu (+ keycloak, see below)
BASE_PATH=/skriptor
BASE_SEG=skriptor
VITE_BASE_PATH=/skriptor/
STORAGE_PROXY_MODE=true
CADDYFILE=Caddyfile.subpath
APP_HOSTNAME=your-host.example
APP_PUBLIC_URL=https://your-host.example/skriptor
MAX_UPLOAD_SIZE=5GB
# this Caddy on high ports, as the external Caddy occupies 80/443 — only on
# loopback, so that nobody bypasses the external proxy (Docker ports bypass ufw):
CADDY_BIND_ADDRESS=127.0.0.1
CADDY_HTTP_PORT=8080
CADDY_HTTPS_PORT=8443
# SSO via an external IdP (recommended, see "External Keycloak in production"):
OIDC_ENABLED=true
OIDC_ISSUER=https://sso.example.com/realms/your-realm
OIDC_INTERNAL_URL=https://sso.example.com/realms/your-realm
# alternatively the bundled Keycloak — hardened only (scripts/patch-keycloak-realm.py):
#   COMPOSE_PROFILES=gpu,keycloak
#   KC_HOSTNAME_URL=https://your-host.example/skriptor/auth   # FULL URL incl. path
#   KC_RELATIVE_PATH=/skriptor/auth                           # build argument (see below)
#   OIDC_ISSUER=https://your-host.example/skriptor/auth/realms/skriptor
#   OIDC_INTERNAL_URL=http://keycloak:8080/skriptor/auth/realms/skriptor
```
Start: `make secrets && docker compose up -d --build`. Important: `VITE_BASE_PATH` is a
**build argument** — after changing it, rebuild the frontend (`docker compose build frontend`).
The same applies to `KC_RELATIVE_PATH` and the Keycloak image (`docker compose build keycloak`);
without a rebuild, the bundled Keycloak refuses to start (`build time options have values that
differ from what is persisted`).
There is no separate mode switch: `CADDYFILE`,
`BASE_PATH`/`BASE_SEG`/`VITE_BASE_PATH` and `STORAGE_PROXY_MODE` together make up subpath mode. A
`DEPLOY_MODE` from older `.env` files was never evaluated and can be removed.

**2. Contract with the outer proxy (your existing reverse proxy).**
Six rules — in practice, each of them has exactly one typical failure:

1. **Do NOT strip the prefix** → `handle`, *not* `handle_path`. The inner Caddy strips it itself.
   If it is stripped, none of its matchers apply.
2. **`header_up Host <APP_HOSTNAME>` is mandatory.** The inner Caddy routes by the
   HTTP host; by default, `reverse_proxy` sends the dial address (`skriptor-caddy-1:443`)
   as the host → no site block matches → **empty `200` response** (`Content-Length: 0`,
   white page). `tls_server_name` only sets the **TLS SNI** (which certificate) and
   does *not* replace it — with `tls internal` you need **both**.
3. **Redirect targets as a full URL.** `redir /skriptor/ 302` is parsed wrongly: Caddy
   reads the leading `/skriptor/` as a **path matcher** and `302` as the target → the redirect
   never fires. Hence `redir https://<host>/skriptor/ 302`.
4. **Specific blocks before the catch-all**, and wrap the catch-all in `handle { … }`
   (a bare `reverse_proxy` collides with the `handle` blocks). Write blocks **across several
   lines**: Caddy does not parse `{ … }` with content on the same line
   (`Unexpected next token after '{' on same line`).
5. **Client IP: `header_up X-Forwarded-For {remote_host}`** in the outer proxy (overwrites instead
   of appending), and narrow `TRUSTED_PROXIES` in the Skriptor stack to the network of the outer proxy
   (`docker network inspect <netz> --format '{{range .IPAM.Config}}{{.Subnet}} {{end}}'`).
   Otherwise all users share the IP of the outer proxy → one shared login rate limit,
   worthless audit IPs.
6. **From Caddy 2.11.6: raise the idle timeouts globally.** Newer Caddy versions abort a
   request or response body that stalls for 1 minute → large uploads end with `502`. Set this in
   the global options block of the outer Caddy (a `timeouts` per route is not enough; the
   server default takes precedence):
   ```
   {
       servers {
           timeouts {
               read_body_idle 5m
               write_idle 5m
           }
       }
   }
   ```

```
your-host.example {
    # existing services (example)
    handle /internal* {
        reverse_proxy <anderer-dienst>
    }

    # /skriptor without slash -> /skriptor/  (target MUST be a full URL)
    handle /skriptor {
        redir https://your-host.example/skriptor/ 302
    }

    # Skriptor under /skriptor/ — do NOT strip the prefix:
    handle /skriptor/* {
        reverse_proxy https://127.0.0.1:8443 {
            transport http {
                tls_insecure_skip_verify        # inner Caddy uses an internal CA
                tls_server_name your-host.example
            }
            header_up Host your-host.example    # without it: empty 200 response
            header_up X-Forwarded-For {remote_host}   # authoritative: real client IP
        }
    }

    # existing main app last (catch-all)
    handle {
        reverse_proxy <haupt-app>
    }
}
```
**Upstream address:** If your outer proxy runs as a *container*, address the inner Caddy over
the shared Docker network by its **container name and port 443**
(`https://skriptor-caddy-1:443`) — the published host port is then irrelevant. If it runs
directly on the host, use `https://127.0.0.1:${CADDY_HTTPS_PORT}` (default `8443`).

**Securing the host ports (`CADDY_BIND_ADDRESS`):** Ports published by Docker bypass
ufw. Without `CADDY_BIND_ADDRESS`, this Caddy listens on **all** interfaces, and anyone
on the network reaches `https://<host>:8443/` directly — bypassing the outer proxy (access rules,
logging). In subpath mode, therefore, set `CADDY_BIND_ADDRESS=127.0.0.1`; an outer proxy on
the host and local tests (`https://127.0.0.1:8443`, `scripts/e2e_smoke.py`) keep
working. A *containerised* outer proxy that addresses the host port via the bridge gateway IP
or `host.docker.internal` does **not** reach loopback — in that case, use the shared
Docker network (see above). Before Docker Engine 28.0, hosts in the same L2 segment could also reach
ports published on `127.0.0.1`.

**3. Verification status:**
- ✅ **Verified in operation on a DGX Spark (GB10):** subpath routing behind an
  external Caddy, local sign-in with cookies scoped to the subpath, CSRF,
  proxy upload/download, GPU transcription **including speaker recognition**
  (~12× real time, see [GPU.md](GPU.md)), and the bundled Keycloak under
  `/<segment>/auth` including correctly served assets.
- ⚠️ **Open:** the complete **end-to-end SSO login** via the *bundled* Keycloak under
  the subpath. For this, the realm must be patched **before the first start**; otherwise
  sign-in fails with `Invalid parameter: redirect_uri` or `invalid_client`:
  `python3 scripts/patch-keycloak-realm.py --public-url https://your-host.example/skriptor`
  and set `KEYCLOAK_REALM_FILE=./keycloak/realm-skriptor.local.json` in `.env`
  (redirect URIs/web origins for the host, random secret in `secrets/oidc_client_secret`,
  demo users removed). `--import-realm` does **not** update a realm that has already been imported
  (in that case, use the admin console or `kcadm.sh`). For production, an **external Keycloak** is the robust choice
  (point `OIDC_ISSUER`/`OIDC_INTERNAL_URL` at it, omit the `keycloak` profile).

### Hardening the bundled Keycloak

- **Production mode:** Keycloak starts with `kc.sh start --optimized` from a locally
  built image (`keycloak/Dockerfile`: version pin, database, health endpoint and
  `KC_RELATIVE_PATH` as build options). Public URLs come only from `KC_HOSTNAME_URL`
  (`KC_HOSTNAME_STRICT=true`), TLS terminates at Caddy (`KC_HTTP_ENABLED`,
  `KC_PROXY_HEADERS=xforwarded`), and `KC_CACHE=local` keeps the single node out of any
  cluster; sessions are stored in the database and survive restarts. After a change to
  `KC_RELATIVE_PATH` or `keycloak/Dockerfile`: `docker compose up -d --build keycloak`
  (`docker compose pull` skips the service). Existing installations switch from `start-dev`
  without a migration: same Keycloak version, same database; realm, users and
  sessions remain. `scripts/test-keycloak-prod.sh` builds and starts it for multihost and
  subpath (CI).
- **Admin console / master realm:** Caddy answers `…/admin/*` and `…/realms/master/*`
  with `403`, except for client IPs from `KC_ADMIN_ALLOW` (CIDRs, space-separated;
  default `private_ranges`) — e.g. only the admins' VPN network. In subpath mode,
  Caddy sees the real client IP only if `TRUSTED_PROXIES` contains the network of the outer proxy.
  Emergency access without the proxy: `kcadm.sh` via `docker compose exec keycloak …`.
  Caddy answers paths containing `;` there with `400`: Keycloak before 26.8 ignores
  `;` path parameters, which the matcher reads as part of the path. `scripts/test-kc-admin-block.sh` checks the
  block (CI).
- **Brute-force protection:** the supplied realm enables it (temporary lockout after 10
  failed attempts, 1 min rising to 15 min). `--import-realm` skips an **already
  existing** realm — for existing installations (and always for `master`), set it once:
  ```
  docker compose exec keycloak bash -c '
    K=/opt/keycloak/bin/kcadm.sh; C="--config /tmp/kcadm.config"
    $K config credentials $C --server "http://localhost:8080${KC_HTTP_RELATIVE_PATH%/}" \
      --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME"
    for r in skriptor master; do
      $K update realms/$r $C -s bruteForceProtected=true -s permanentLockout=false \
        -s failureFactor=10 -s waitIncrementSeconds=60 -s maxFailureWaitSeconds=900 \
        -s maxDeltaTimeSeconds=43200
      $K get realms/$r $C --fields realm,bruteForceProtected,failureFactor
    done
    rm -f /tmp/kcadm.config'
  ```
  (prompts for the Keycloak admin password; default in `secrets/keycloak_admin_password`).
  Unlock locked accounts: admin console → Users → *Unlock*, or
  `$K delete attack-detection/brute-force/users -r skriptor $C`.
- **Roles in the token (scope mapping instead of *Full Scope Allowed*):** Keycloak 26.8 marks the
  client switch *Full Scope Allowed* as deprecated and, every time it issues a token for a
  client that still uses it, logs a warning (`…TokenEndpoint.full-scope-allowed`). The
  supplied realm turns it off on the client `skriptor` and, via scope mapping, grants only the
  realm roles `skriptor-admin` and `skriptor-user`: the access token now carries only these
  instead of all of the user's roles (`offline_access`, `default-roles-skriptor`, `account` roles).
  Roles of the client `skriptor` itself are always in the token. Convert existing realms once
  (first the scope mappings, then the switch; aborts before the switch if an error occurs):
  ```
  docker compose exec keycloak bash -c '
    set -e; K=/opt/keycloak/bin/kcadm.sh; C="--config /tmp/kcadm.config"; R="-r skriptor"
    trap "rm -f /tmp/kcadm.config" EXIT
    $K config credentials $C --server "http://localhost:8080${KC_HTTP_RELATIVE_PATH%/}" \
      --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME"
    CID=$($K get clients $R $C -q clientId=skriptor --fields id --format csv --noquotes)
    ROLES=""
    for r in skriptor-admin skriptor-user; do
      ROLES="$ROLES${ROLES:+,}$($K get roles/$r $R $C --fields id,name)"
    done
    echo "[$ROLES]" | $K create clients/$CID/scope-mappings/realm $R $C -f -
    $K update clients/$CID $R $C -s fullScopeAllowed=false
    $K get clients/$CID $R $C --fields clientId,fullScopeAllowed --format csv --noquotes
    $K get clients/$CID/scope-mappings/realm $R $C --fields name --format csv --noquotes'
  ```
  The output must end with `skriptor,false` and the two roles; a second run does no
  harm. If `OIDC_ADMIN_ROLES` or `OIDC_REQUIRED_ROLES` name further realm roles, they belong in
  the `for` list: Skriptor takes the role from the token at every SSO login; without
  scope mapping, SSO admins lose their admin privileges there, and sign-ins without the required role
  are rejected. This applies from the next token issued; to revert:
  `$K update clients/$CID $R $C -s fullScopeAllowed=true`. Do not convert the built-in clients `admin-cli` and
  `security-admin-console` (realm `master`): Keycloak exempts them from the warning,
  and without *Full Scope Allowed*, signing in to the admin console can fail.

## TLS / domains

Dev uses Caddy's internal CA (`tls internal`, hard-coded in the Caddyfiles; there is no `.env` switch
for it, and a `TLS_MODE` from older `.env` files was never evaluated).
For production, in `caddy/Caddyfile`:
- Replace the `*.localhost` host names with real domains (`APP_HOSTNAME`, `AUTH_HOSTNAME`, `S3_HOSTNAME`).
- Remove the `tls internal` lines → Caddy obtains Let's Encrypt certificates automatically.
- Set `email <address>` in the global block (ACME).
- Point the domains' DNS at the host and make ports 80/443 reachable.
- **HSTS** (`HSTS_VALUE`, default `max-age=31536000`): applies only to this host, not to
  its subdomains. Only append `includeSubDomains` once **all** subdomains speak HTTPS
  permanently. `preload` only if `APP_HOSTNAME` is the main domain and you deliberately want it on
  the browsers' preload list (hstspreload.org): the entry applies to all subdomains and
  can only be removed again over the course of months. Example:
  `HSTS_VALUE="max-age=31536000; includeSubDomains; preload"`. In subpath mode, HSTS applies to
  the **whole** host, i.e. also to the other apps behind the outer proxy; agree stricter values
  with its operator. Then `docker compose up -d caddy`.

## Secrets

- `make secrets` generates strong random values in `./secrets/` — **directory `0700`, files
  `0644`**, gitignored. The world-read bit is intentional: the containers run as non-root
  (uid 10001) and otherwise cannot read bind-mounted secrets on native Linux
  (`SettingsError … from SecretsSettingsSource`). Protection comes from the `0700` directory.
- **Regenerate before production** and set `secrets/oidc_client_secret` to the real client secret.
- **Optional secrets** `secrets/hf_token` (speaker recognition) and `secrets/smtp_password`
  (SMTP relay with authentication) are created empty by `make secrets`. Compose mounts `hf_token` only into the
  workers, `smtp_password` into the workers and the API (approval e-mails in pilot mode); migrate and
  maintenance get neither. Alternatively, the values can be set as `HF_TOKEN` or `SMTP_PASSWORD` in
  `.env`: a non-empty value there takes precedence; an empty one counts as not set. With the token
  in the file, also set `DIARIZATION_ENABLED=true` in `.env` (the API does not see the token).
  After changing a file, recreate the services that use it
  (`docker compose up -d --force-recreate api worker`, GPU: `api worker-gpu`).
  **When updating** to this version, `secrets/smtp_password` must exist; otherwise the API and
  worker do not start: `make secrets` adds missing files and overwrites none (it prints only
  passwords it has just created; existing ones it names by their file), or
  `touch secrets/smtp_password && chmod 644 secrets/smtp_password`.
- **MinIO:** `minio_access_key`/`minio_secret_key` are the **root** credentials; only `minio` and
  `minio-init` mount them. api, migrate, maintenance and the worker use the service user from
  `minio_app_access_key`/`minio_app_secret_key` (inside the container under the names
  `/run/secrets/minio_access_key|minio_secret_key`, which the app reads). Its policy `skriptor-app`
  allows only objects in the two buckets and their lifecycle (maintenance sets the rules, see
  "Retention & pilot mode"): no admin API, no other buckets, no creating or deleting
  buckets. `minio-init` creates or updates buckets, user and policy on every `up`;
  if a step fails, api, maintenance and the worker do not start
  (`docker compose logs minio-init`). If MinIO is not reachable or rejects the
  root credentials (e.g. after regenerating `secrets/minio_secret_key` with an existing
  data volume), `minio-init` states the reason and gives up after about 2 minutes. It also aborts
  if the service user is disabled (it does not re-enable it) or has more privileges than
  `skriptor-app` (additional policies or groups; remove them with `mcx admin policy detach …` or
  `mcx admin group rm …`). **When updating** to this version, run `make secrets` before the `up`
  (adds `minio_app_access_key`/`minio_app_secret_key` and overwrites
  nothing; `make up`/`make up-gpu` do this themselves); otherwise Compose aborts and the old containers
  keep running with the root credentials. With overlay files (`-f`, `COMPOSE_FILE`), check that
  none of them attaches the root secrets to api, maintenance or the worker again (a `- minio_access_key` in the
  overlay silently wins); expected: `['minio', 'minio-init']`:

  ```bash
  docker compose config --format json | python3 -c 'import json,sys; s=json.load(sys.stdin)["services"]; print(sorted(n for n, v in s.items() if {x["source"] for x in v.get("secrets", [])} & {"minio_access_key", "minio_secret_key"}))'
  ```
- **Operating MinIO directly** (`mcx`, with the root credentials from `minio-init`, not in the
  process list):

  ```bash
  mcx() { docker compose run --rm --no-deps -T --entrypoint /bin/sh minio-init -c \
    'printf "%s\n%s\n" "$(cat /run/secrets/minio_access_key)" "$(cat /run/secrets/minio_secret_key)" \
       | mc alias set local http://minio:9000 >/dev/null && mc "$@"' mc "$@"; }
  mcx admin user info local "$(cat secrets/minio_app_access_key)"   # PolicyName: skriptor-app
  mcx ilm rule ls local/uploads
  ```
- **Rotating the service user** (only the secret; a new access key would leave the old user
  active): `rm secrets/minio_app_secret_key && make secrets`, then
  `docker compose run --rm minio-init` (sets the new secret), and recreate api, maintenance and
  the worker: `docker compose up -d --no-deps --force-recreate api maintenance worker`, on the
  GPU host `docker compose up -d --no-deps --force-recreate api maintenance worker-gpu` (a
  service named explicitly starts even outside the active profiles, so there `worker` would start the CPU worker);
  with profile `backup`, also `pg-backup`, which reads the bucket with the same user.
  In between, storage accesses fail briefly.
- **Service user compromised:** disable it, new keys, delete the old user. `minio-init` does not
  re-enable the old user and creates the new one:

  ```bash
  old="$(cat secrets/minio_app_access_key)"
  mcx admin user disable local "$old"
  rm secrets/minio_app_access_key secrets/minio_app_secret_key && make secrets
  docker compose run --rm minio-init
  docker compose up -d --no-deps --force-recreate api maintenance worker   # GPU host: worker-gpu; profile backup: + pg-backup
  mcx admin user remove local "$old"
  ```
- **Prod fail-fast:** With `ENVIRONMENT=prod`, api, migrate and the worker refuse to start if
  `app_secret_key` is shorter than 32 characters, `postgres_password`/`redis_password`/MinIO keys are empty
  or placeholders, `COOKIE_SECURE=false` is set, or, with `OIDC_ENABLED=true`, the
  public dev client secret is still in `secrets/oidc_client_secret`. The message names only
  field names, never values. **Caution:** do **not** regenerate the `app_secret_key` of an existing
  instance — separate keys for TOTP (stored 2FA secrets would become
  unreadable, accounts with 2FA could no longer sign in) and CSRF signatures are derived from it via HKDF.
  Rotation of all secrets, for this key only in an emergency:
  [RUNBOOKS.md](RUNBOOKS.md#rotating-secrets).
- For real secret management (Vault, Docker Swarm/K8s secrets), switch the `secrets:` entries in
  `docker-compose.yml` to external sources.

## Restricted DB role for api, maintenance service and worker (optional)

By default, api, `maintenance`, the worker and `migrate` connect as `POSTGRES_USER`. The
Postgres image creates this account as a **superuser** that owns all tables. If
`POSTGRES_APP_USER` is set in `.env`, api, `maintenance` and the worker (including
`docker compose exec api python -m app.manage …` and the `make` commands for retention and the
erasure journal) instead connect as a separate role that may only read and write rows (`SELECT`,
`INSERT`, `UPDATE`, `DELETE`): no DDL, no `TRUNCATE`, no superuser privileges such as
`COPY … TO PROGRAM` or reading server files, `alembic_version` read-only. Deletion runs,
pseudonymisation and the erasure journal need nothing more. The owner password is then no longer in
these containers. `migrate` and `pg-backup` remain owner: after every `alembic upgrade`,
`migrate` creates the role or resets its password and privileges, in the same transaction as the
migrations (`app/db_roles.py`). This also applies to existing volumes, because the image's init scripts
only run when the data directory is empty.

```bash
make secrets                                  # creates only the missing secrets/postgres_app_password
echo 'POSTGRES_APP_USER=skriptor_app' >> .env
docker compose up -d                          # migrate creates the role, the services reconnect
docker compose exec postgres psql -U <POSTGRES_USER> -d <POSTGRES_DB> \
  -c '\du skriptor_app' -c '\dp audit_events'  # skriptor_app=arwd, no attributes
```

- **Requirements:** The role name consists of lower-case letters, digits and `_`, does not start
  with `pg_` and differs from `POSTGRES_USER`. The password has at least 16 characters
  (`make secrets`: 64 hex characters). An existing role of this name must neither be a
  superuser nor have further attributes or role memberships. Otherwise `migrate` aborts
  (the migrations are rolled back), and api, `maintenance` and the worker do not start.
- **Rotating the password:** replace `secrets/postgres_app_password`, then
  `docker compose run --rm migrate` and
  `docker compose up -d --force-recreate api maintenance worker` (GPU: `worker-gpu`).
- **Back to the owner:** remove `POSTGRES_APP_USER` from `.env` and run `docker compose up -d`. The role
  can stay; remove it as the owner with `DROP OWNED BY skriptor_app; DROP ROLE skriptor_app;`.
- **Restore:** `pg_dump` contains no roles. On a fresh cluster the role is missing, and
  `pg_restore --exit-on-error` would abort at `GRANT … TO skriptor_app`; a dump from before the
  switch contains no privileges for the role at all. Therefore, in step 3 of "Restore" (section
  "Backups"), also pass `--no-privileges` to `pg_restore`; the subsequent
  `docker compose run --rm migrate` recreates the role and privileges.
- **Limits:** The role still reads and changes all of the app's rows, i.e. accounts (including
  `app_role`), jobs and the audit log (`audit_events`, including `UPDATE`/`DELETE`). It prevents
  superuser abuse and schema changes from a compromised api, a compromised
  maintenance service or worker, not the manipulation of app data.

## Image pinning

Third-party images are pinned as **tag + multi-arch index digest** (`name:tag@sha256:…`), in
`docker-compose.yml` and in the `FROM` lines of `backend/Dockerfile`, `frontend/Dockerfile`,
`backup/Dockerfile`, `minio/Dockerfile` and `keycloak/Dockerfile`, plus the BuildKit frontend in
the `# syntax=` line of `backend/Dockerfile`.
Docker pulls by digest (same pin for amd64 and arm64); the tag names the version.
Dependabot bumps tag and digest together and also proposes a new digest when a
tag has been rebuilt with base security updates. These remain manual: majors, Python minors,
Prometheus outside the LTS line, the BuildKit frontend `docker/dockerfile` (Dependabot does not read
the `# syntax=` line) and the BuildKit daemon with which the CI builds the images
(`driver-opts: image=moby/buildkit:…` in `.github/workflows/ci.yml`; the digest of a release that is
at least 7 days old, via `docker buildx imagetools inspect moby/buildkit:vX.Y.Z`). The CI
(`scripts/check-image-pins.py`) rejects third-party images without a digest: Compose images that no
Compose service builds itself, the `# syntax=` line and every image a Dockerfile names
(`FROM`, `COPY --from`, `RUN --mount=…,from=…`). Only a name that a
preceding `FROM … AS` declares counts as a build stage; a bare name such as `redis` is an image.

Compose always builds the self-built images (`skriptor/api`, `skriptor/worker-cpu`, `skriptor/worker-gpu`,
`skriptor/frontend`, `skriptor/backup`, `skriptor/minio`) from the source code
and never pulls them
(`pull_policy: build`). The name `skriptor/…` points to Docker Hub, and the `skriptor` namespace
there does not belong to this project: without this setting, `docker compose pull` (and `up`,
as long as the image is missing locally) would pull a third-party image of this name and start it with the secrets.
Consequences:

- `docker compose pull` reports these services as `Skipped` and pulls only the third-party images.
- Every `docker compose up` and `docker compose run` rebuilds them, like `--build` (which `make up`
  sets anyway). From the build cache this takes seconds; after `docker builder prune`, the
  GPU worker also rebuilds CTranslate2. `--no-build` starts with the existing images without building
  (this is how the rollback under "Updates & rollback" starts the images of the old tag).
- `--pull always` on `up` or `run` without `--build` overrides `pull_policy` and pulls the
  `skriptor/*` images from Docker Hub after all: do not use it.
- The bundled Keycloak (`keycloak/Dockerfile`) has no image name, so Compose never pulls it
  either. It deliberately has no `pull_policy: build`: an `up` without `--build` keeps its
  built image; a bumped Keycloak version (irreversible schema migration) only starts
  with `--build` (see below).

Renewing by hand (always change tag and digest together, keep the three `postgres` pins identical):

```bash
docker buildx imagetools inspect postgres:17.12-alpine          # linux/amd64 and linux/arm64?
docker buildx imagetools inspect postgres:17.12-alpine --format '{{.Manifest.Digest}}'
```

Images pulled by digest appear in `docker images` without a tag (`<none>`): do not run
`docker image prune` between `docker compose pull` and `up`.

Caddy before 2.11.6 does not know the `timeouts` options of the Caddyfiles: rolling Caddy back to
an older version also requires the Caddyfiles of that version.

Minor/patch updates of Postgres and Redis run in place, without dump/restore. **Keycloak**
irreversibly migrates its database schema and the realm data at the first start of a new version,
even for patch versions (26.8.2: new client scope `kc-admin-api` in every realm,
without which the admin REST API rejects a token; `kcadm.sh` via `admin-cli` as in this guide
gets it automatically; your own clients for the admin API need it). Back up first:

```bash
docker compose exec -T keycloak-db pg_dump -U keycloak -d keycloak -F c > kc-$(date +%F).dump
```

The version is in the `FROM` line of `keycloak/Dockerfile`; after bumping it,
`docker compose up -d --build keycloak` (an `up` without `--build` keeps the built image).

Resetting the image alone is **not** enough: the old version appears to start healthy on the migrated
schema, but sign-in ends with HTTP 500. The way back is only via the dump (changes
since the upgrade are lost):

```bash
docker compose stop keycloak
docker compose exec -T keycloak-db psql -U keycloak -d postgres -v ON_ERROR_STOP=1 \
  -c 'DROP DATABASE keycloak WITH (FORCE)' -c 'CREATE DATABASE keycloak OWNER keycloak'
docker compose exec -T keycloak-db pg_restore -U keycloak -d keycloak --exit-on-error < kc-<datum>.dump
# restore the old FROM line in keycloak/Dockerfile, then:
docker compose up -d --build keycloak
```

Then open the sign-in page; `docker compose logs keycloak` must not contain
`Possibly incorrect state of migration`.

### Security updates on rebuild

`backend/Dockerfile` (api, CPU worker), `frontend/Dockerfile`, `backup/Dockerfile` and
`minio/Dockerfile` (`minio`, `minio-init`) apply, during the build, the Debian or
Alpine security updates that are still missing in the pinned base image
(`apt-get upgrade`, `apk upgrade`). Docker puts this layer into the build cache: every later
`docker compose up`, `run` or `build` (including `make up`) takes it from there as long as the
base image and build argument do not change, and brings **no** newer packages. The CI rebuilds the
layer on every run (build argument `OS_UPGRADE_CACHE_BUST` = run ID) and scans the images
with Trivy.

To fetch fresh updates: set `OS_UPGRADE_CACHE_BUST` in `.env` to a new value (e.g.
the date, `OS_UPGRADE_CACHE_BUST=2026-12-04`), then proceed as with every update (drain the worker first,
"Updates and restarts without losing jobs (Drain)"):

```bash
docker compose up -d --build
```

- **The value stays in `.env`.** Compose rebuilds the self-built images on every `up` and `run`
  (`pull_policy: build`); without the value (default `0`), it would take the old layer from the
  cache again. A one-off `docker compose build --build-arg OS_UPGRADE_CACHE_BUST=…` therefore only lasts
  until the next `up`.
- The upgrade layer and everything after it are rebuilt (in the api image also the
  Python dependencies, in the CPU worker torch and the ML stack); the rest comes from the cache.
- The new images replace those under the current `IMAGE_TAG`; the source revision is the same. If you
  want to keep the previous ones for a rollback, set a new `IMAGE_TAG` at the same time ("Updates
  & rollback").
- Alternative: `docker compose build --no-cache`, then `docker compose up -d`. This rebuilds all active
  images without the cache, and they stay in the cache afterwards, but it takes longer (with the GPU worker also
  CTranslate2).
- The GPU worker (`backend/Dockerfile.gpu`) has no upgrade layer; its base image (NGC)
  is bumped by hand (docs/GPU.md), and only `--no-cache` renews its apt layers. The
  bundled Keycloak has no package manager; Keycloak publishes rebuilds with
  base updates as tag `X.Y.Z-N`, which Dependabot proposes. The other third-party images run
  unchanged; their updates arrive as new tags or digests via Dependabot (Postgres, Redis,
  Caddy, Prometheus). MinIO server and client come as Alpine packages with the upgrade layer
  of `minio/Dockerfile`; a new Alpine build of MinIO therefore reaches the host with a new
  `OS_UPGRADE_CACHE_BUST`.

## Updates & rollback

The self-built images `skriptor/api` (also used for `migrate` and `maintenance`),
`skriptor/worker-cpu`, `skriptor/worker-gpu`, `skriptor/frontend`, `skriptor/backup` and
`skriptor/minio` (also used for `minio-init`) share
the tag `IMAGE_TAG`; without an entry in `.env`, this is the release version from
`docker-compose.yml`. Compose, by contrast, builds the bundled Keycloak (`keycloak/Dockerfile`)
without `IMAGE_TAG` as `skriptor-keycloak`; a rollback rebuilds it from the old version if
Keycloak has changed (step 4). If an update is built under a
**new** tag, the predecessor's images stay in place, and a rollback only switches the
tag back, without a rebuild (important for the GPU image). The tag name does not change the build cache:
only what has changed in the source revision or in `OS_UPGRADE_CACHE_BUST` ("Security updates
on rebuild") is rebuilt. An `up` without `--no-build` after a rollback with a newer
value therefore rebuilds the api, CPU worker, frontend, backup and MinIO images of the old tag (not the GPU worker).

- **Tag scheme:** for a release, the version (delete the `IMAGE_TAG` line in `.env`); for
  interim builds, version plus commit, e.g. `0.2.0-1a2b3c4` (`git rev-parse --short HEAD`). Without
  its own tag, an interim build overwrites the images of the release it is based on.
- **`IMAGE_TAG` belongs in `.env`**, not only in the shell: every later call
  (`docker compose up`, `run --rm migrate`, `make migrate`) must resolve the same tag; otherwise
  it builds and starts the images under the default tag (`pull_policy: build`, "Image pinning") and
  overwrites those of the release in the process. Conversely, an `IMAGE_TAG` exported in the
  shell takes precedence over `.env` (`unset IMAGE_TAG`). An `image:` line for these services
  in a `docker-compose.override.yml` also overrides `IMAGE_TAG`.
  `docker compose config --images` shows the images that Compose actually uses.
- **Between `git pull` and the new `IMAGE_TAG`**, no `docker compose up` or `run` without
  `--no-build`: Compose builds the self-built images on every call and would build the new version under the
  old tag, i.e. overwrite the images for a rollback.
- In versions without `IMAGE_TAG` (up to and including 0.2.0), the tag is hard-coded in
  `docker-compose.yml`. A rollback to them works the same way; `IMAGE_TAG` just has no effect there.

Update (note the values marked `->` for a rollback):

```bash
git rev-parse --short HEAD                                    # -> OLD_REF
docker compose ps -a --format '{{.Image}}' | grep '^skriptor/' | sort -u   # -> OLD_TAG (after ':')
docker compose run --rm migrate alembic current               # -> OLD_REV (only the ID, e.g. 0002)
# dumps of both databases; unencrypted with personal data, hence 0700 and
# not in ./backups (whose encrypted sets may be copied off-site):
install -d -m 700 backups-pre-update
D=backups-pre-update/$(date +%Y%m%d-%H%M%S); echo "$D"        # -> DUMP
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -F c' \
  > "$D-app.dump"
docker compose exec -T keycloak-db pg_dump -U keycloak -d keycloak -F c \
  > "$D-kc.dump"                                              # only with the keycloak profile
ls -l "$D"-*.dump                                             # no file with 0 bytes
git checkout main && git pull                                 # release: then git checkout v<Version>
# .env: IMAGE_TAG=<new tag> (release: delete the line). The tag must not exist yet:
for i in $(docker compose config --images | grep '^skriptor/' | sort -u); do
  docker image inspect "$i" >/dev/null 2>&1 && echo "ALREADY EXISTS: $i"
done
# drain the worker; otherwise the API stays down until the running job ends
# ("Updates and restarts without losing jobs (Drain)", steps 1 and 2)
docker compose up -d --build
docker compose restart caddy                                  # load the Caddyfiles of the new version
docker image ls 'skriptor/*'                                  # old and new tag side by side
```

With the `keycloak` profile active, take the Keycloak dump before **every** update: only the new
version shows whether the Keycloak image changes, and `up` starts the new version immediately, which
irreversibly migrates its schema in the process ("Image pinning"). Unlike the sets of the
`backup` profile, the dumps are unencrypted: a rollback should work without the private age key, which
is not stored on the server. That is why they are in `backups-pre-update/` (gitignored), outside
`./backups`, whose rotation does not cover them and which may be copied off-site
unchanged. The timestamp in the name prevents a second update on the same day from overwriting the dump.
Caddy reads the Caddyfiles (bind mount) only
at start-up, and Compose does not restart it if only `api` or `frontend` change; hence
the restart.

Rollback without a rebuild:

```bash
OLD_REF=<…> OLD_TAG=<…> OLD_REV=<…> DUMP=<…>                 # the noted values
# 1. Check before anything is stopped:
git status --porcelain --untracked-files=no                   # must be empty, see below
for i in $(docker compose config --images | grep '^skriptor/' | cut -d: -f1 | sort -u); do
  docker image inspect "$i:$OLD_TAG" >/dev/null || echo "MISSING: $i:$OLD_TAG"   # then abort
done
git diff "$OLD_REF" -- docker-compose.yml keycloak/Dockerfile \
  | grep '^[-+].*keycloak/keycloak:'                          # match: steps 3 and 4
ls -l "$DUMP"-*.dump                                          # for step 3 and the emergency path (see below)
# 2. Only if `alembic current` does not show OLD_REV: downgrade with the NEW image
#    (drain running jobs first, see "Drain")
docker compose run --rm migrate alembic current
docker compose stop api maintenance worker worker-gpu
docker compose run --rm migrate alembic downgrade "$OLD_REV"
# 3. Only with the keycloak profile and a match in step 1: restore the Keycloak dump from before the update
docker compose stop keycloak
docker compose exec -T keycloak-db psql -U keycloak -d postgres -v ON_ERROR_STOP=1 \
  -c 'DROP DATABASE keycloak WITH (FORCE)' -c 'CREATE DATABASE keycloak OWNER keycloak'
docker compose exec -T keycloak-db pg_restore -U keycloak -d keycloak --exit-on-error \
  < "$DUMP-kc.dump"
# 4. Check out the old version, switch the tag back, start without building the app images
git checkout "$OLD_REF"
# .env: IMAGE_TAG=<OLD_TAG> (versions up to 0.2.0: no effect, tag hard-coded in docker-compose.yml)
docker compose build keycloak                     # only with the keycloak profile and a match in step 1
docker compose up -d --no-build
docker compose restart caddy
```

`--no-build` prevents Compose from rebuilding the self-built images from the source revision just checked out
under the old tag; without the flag, Compose rebuilds them (versions with
`pull_policy: build`, "Image pinning") or, if an image is missing, first tries a pull from
the registry (older versions such as 0.2.0). With the flag, `up` aborts if an image is missing (Compose v5:
`No such image`); older Compose versions may try a pull first. That is why step 1 finds
missing images before anything is stopped. The Compose file and the Caddyfiles come from the
working directory and are therefore part of the rollback. Without Git on the server (copied version),
keep the files of the old version and copy them back; `.env`, `secrets/`, `backups/` and
`backups-pre-update/` stay as they are.

- **Local changes** to versioned files (e.g. `caddy/Caddyfile`, "TLS / domains") are shown by
  `git status` in step 1. Put them aside with `git stash` before step 2 and bring them back with
  `git stash pop` after step 4 (resolve conflicts by hand). Otherwise `git checkout` aborts in step 4,
  at a point when the API and worker are already stopped and the database has been downgraded.
- **Without Git, one directory per version:** unpack the new version next to the old one and,
  before the first `make secrets` or `up`, copy your own git-ignored files into it: `.env` (with the
  new `IMAGE_TAG`), `docker-compose.override.yml`, `secrets/`, the realm file `KEYCLOAK_REALM_FILE`
  points to (`keycloak/*.local.json`), your logos `frontend/public/brand-*` and `custom-*`
  (otherwise the frontend image is built without them), your `deploy-*/` bundle and, if you keep them
  there, `backups/`, `backups-pre-update/` and `backups-keycloak/`. Make your changes to versioned
  files (e.g. `caddy/Caddyfile`, "TLS / domains") again in the new files, which may have changed
  as well; your own Caddyfile, if `CADDYFILE` names one, goes into the new `caddy/`.
  `docker-compose.yml` sets the project name `skriptor`, so the new directory runs the same stack
  with the same volumes; the old directory stays as the way back. Unpacked from a
  `git archive`, the admin area also shows the commit ("Version and update check").
- **Migrations:** Without step 2, `migrate` aborts with the old image (unknown revision),
  and the API and worker do not start; example 0002 under "Health / operations". If the downgrade
  fails, instead restore the app dump from before the update into an empty database and continue with
  step 3 (data since the update is lost):

  ```bash
  docker compose stop api maintenance worker worker-gpu
  docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1 \
    -c "DROP DATABASE $POSTGRES_DB WITH (FORCE)" \
    -c "CREATE DATABASE $POSTGRES_DB OWNER $POSTGRES_USER"'
  docker compose exec -T postgres \
    sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --exit-on-error' < "$DUMP-app.dump"
  ```

  The dump also brings back accounts and jobs that were deleted since the update. From
  this version on, the erasure journal knows them (file in the volume `erasurejournal`): after step 4,
  `docker compose stop maintenance`, `make erasure-replay DRY_RUN=1`, `make erasure-replay` and
  then `docker compose up -d --no-build` again ("Backups", "Restore", steps 8 and 9). With an
  older target version without an erasure journal, delete these accounts and jobs again by hand.

- **Keycloak:** An image rollback does not undo Keycloak's schema migration; the
  old version answers sign-in on the migrated schema with HTTP 500. Therefore run step 3 with
  the dump `$DUMP-kc.dump` from the update block whenever the `git diff` in step 1 shows a changed
  Keycloak line. The comparison runs against the working directory and is empty after
  `git checkout "$OLD_REF"`, so it belongs before step 4. Changes in Keycloak since the update
  (accounts, passwords, roles) are lost in the process.
- **Afterwards**, the repository is on a detached HEAD (`detached HEAD`), on which `git pull`
  fails. The next update therefore starts with `git checkout main` (included in the update block)
  or the target tag.
- **Browser:** The `frontend` job replaces the SPA files; reload open tabs after an update or a
  rollback.
- **Clean-up:** Delete older tags only once the new version is confirmed, and keep at least the
  direct predecessor, e.g. `docker image rm skriptor/worker-gpu:<tag>`. The dumps in
  `backups-pre-update/` contain personal data, including that of deleted accounts: do not keep them
  longer than the images of the version they come from ([PRIVACY.md](PRIVACY.md),
  residual copies). Check the space with `docker system df`: the tags share common
  layers; from the first changed layer on, an image exists twice. `docker image prune -a` and
  `docker system prune -a` delete all images without containers, i.e. also the rollback images.

### Version and update check

The card **"System"** under Administration shows admins the running version, the build (the first
seven characters of the commit, the whole SHA as a tooltip) and a link to the releases page on
GitHub (`GET /api/admin/system`, admins only). Visitors without an admin session learn nothing
about the version: neither the footer nor `/api/branding` names it.

The build comes from `backend/app/REVISION`. `git archive` and GitHub's source tarballs write the
commit's SHA into this file (`export-subst` in `.gitattributes`), so an installation from such an
archive (one directory per version, see above) knows its commit without a `.git` directory in the
image. A git checkout keeps the placeholder `$Format:%H$`, and the card says "unknown (no release
archive)". An archive of a release tag (from the first release with this card on; older tags have
no `REVISION`):

```bash
V=X.Y.Z   # the release tag without "v"
git archive --format=tar.gz --prefix="skriptor-$V/" -o "skriptor-$V.tar.gz" "v$V"
```

Whether a newer release exists, the card says only with `UPDATE_CHECK=true` in `.env` (default
`false`):

- **When:** only when an admin opens the admin area, never in the background: while nobody opens
  it, no request leaves the server. The API keeps the result in its process for 24 hours, after a
  failure for one hour; a restart forgets it.
- **What:** one HTTPS request to `https://api.github.com/repos/<UPDATE_CHECK_REPO>/tags` (5 s
  timeout, no redirects, at most 1 MiB), with the User-Agent `Skriptor-update-check` and without
  credentials, cookies, user data, version or host name. GitHub sees the server's IP address
  ([PRIVACY.md](PRIVACY.md), "Outbound connections").
- **Evaluation:** only tags of the form `v1.2.3` or `1.2.3` count (no pre-releases); the highest is
  compared with the running version. The card links to that tag's page; the links are built from
  `UPDATE_CHECK_REPO` and the tag, never taken from the answer.
- **Failures** (no internet access, GitHub's limit of 60 anonymous requests per hour and IP
  address, an unexpected answer): the card shows "Check failed" and the releases link; the API logs
  `update_check_failed` with the reason, without the response.
- **`UPDATE_CHECK_REPO`** (default `nilsmodel/skriptor`): another repository as `owner/name`, e.g.
  your own fork; it also sets the releases link. Any other value stops the API at startup. Only the
  `api` service gets both variables.

With the check off, the card shows the releases link and the hint that the check is off; the
browser contacts GitHub only when an admin follows a link.

### torch in the CPU worker

The CPU worker installs torch, torchaudio and torchcodec from the PyTorch CPU index in the
versions given by `TORCH_SPEC` (currently torch 2.15.0, torchaudio 2.11.1, torchcodec 0.17.0). The value
appears twice, as the default in `backend/Dockerfile` (the CI builds and scans with it) and as a
build argument of the service `worker` in `docker-compose.yml`; a test keeps both identical. whisperx
is added with `--no-deps` because it still pins torch 2.8 itself; pip resolves the rest of `[worker]`
against this torch, and a `pip check` makes the build fail if something does not
fit together. Dependabot does not see `TORCH_SPEC`: bump torch by hand (both places; the
torchcodec version must match torch), build the worker and run a job with alignment.
The GPU worker uses the torch of its NGC image and is not affected
(docs/GPU.md).

## Branding & i18n

Brand, organisation, logos and accent colours are configurable through `BRAND_*` environment variables
and are delivered to the SPA at `/api/branding` — no backend rebuild needed. Logo assets live in
`frontend/public/` (after a change: `docker compose build frontend`). The web interface is in German, English and French. `DEFAULT_LOCALE` (`de`|`en`|`fr`) sets the
language for visitors who have not picked one and whose browser language the interface does not
offer; without it, that is German. Case and region do not matter (`EN`, `en-US` and `en_GB` mean
`en`). Any other language also means German: the API then logs the warning
`default_locale_unsupported` at startup and starts as usual.

**Accent colours and contrast:** `BRAND_PRIMARY` (light theme) and `BRAND_PRIMARY_DARK` (dark
theme) fill the main buttons, whose text is white (`#fff`) in the light theme and almost black
(`#0d0f13`) in the dark theme. For that text to stay readable (WCAG 1.4.3, 4.5:1), `BRAND_PRIMARY`
needs at least **4.5:1 contrast against `#fff`** and `BRAND_PRIMARY_DARK` at least **4.5:1 against
`#0d0f13`**. Links use the same colours on the page and on cards, so leave some margin: the default
colours `#2563eb` and `#5b7cfa` reach 5.17:1 and 5.21:1.

**Privacy notice and legal notice** (decision D15): the sign-in page, the waiting page of pilot
mode and the footer link the operator's privacy notice and legal notice (new tab). Admins set
both links under **Administration → "Legal links"** (or with `PUT /api/admin/settings`, see
"Retention & pilot mode"); they are stored in the table `runtime_settings` and apply at once, the
footer of the admin's own page included, without a restart. Allowed are absolute `http(s)` URLs
with a host and paths on this host that start with a single `/` (`/datenschutz.html`), at most
2048 characters and without spaces; empty = no link. The API checks every value again when it is
saved (otherwise `422`), and every change is recorded in the audit log (`legal_links_changed`
with the old and new value of each link that changed). Next to them there is always the link
"Retention periods" to the public page `/retention`, which shows the configured periods in words
(from `GET /api/privacy/policy`, without sign-in). Skriptor does not write any legal texts itself;
what belongs in them: [PRIVACY.md](PRIVACY.md).

`PRIVACY_URL` and `IMPRINT_URL` in `.env` are only **initial values**: they are applied once, at
a new installation or at the update that adds the setting (migration `0008` copies the current
values into the stored row), and when the row is missing (restored or truncated database). After
that, changing them in `.env` has no effect. A value that is not allowed still prevents the API,
the worker and the migration from starting.

**`LEGAL_LINKS_LOCKED=true`:** The `.env` values always apply (config as code): the card shows them
read-only, and changes through the admin API are rejected with `409`. The stored links stay as
they are and apply again once the switch is back at `false`. Only the `api` service reads the
switch.

## Retention & pilot mode

Admins change retention periods and pilot mode at runtime; they are stored in the table
`runtime_settings` (exactly one row, which also holds the links to the privacy notice and legal
notice, see "Branding & i18n"). The `.env` values (`RETENTION_*`, `PILOT_MODE`, see
`.env.example`) are only **initial values**: they are applied once, at a new installation or at the
update that creates the table (migration `0003`). After that, the stored row applies.

Admins change the periods under **Administration → "Retention & deletion"** (or through the admin
API below); the `maintenance` service puts them into effect (see "Maintenance service & deletion
runs"). The card shows the effective mode, checks the rules as you type, calculates a **preview**
(what a run would delete now with the values in the form, even unsaved ones; nothing is changed in
the process), starts a run (**"Run now"**) and shows the run history and the state of the
lifecycle rules. Before deletion is switched on, or a period is shortened while deletion is active,
it shows what the next run would delete and asks for confirmation: shortened periods also apply to
existing data.
After an update it shows the notice "preview only" with the button "Activate retention"; with
`RETENTION_LOCKED=true` it is read-only (preview and "Run now" still work). On a phone, the form and
the run history are shown in a single column and as cards respectively.

**Mode** (`RETENTION_MODE`): `off` (no periods, not even counted; the steps marked "always" in the
section "Maintenance service & deletion runs" still run), `dry_run` or `preview` (preview: only
count what would be deleted) or `on` (delete). An empty `RETENTION_MODE` means `dry_run`;
`.env.example` sets `on` for new installations. Periods in days, `0` = unlimited. Rules that the
database also enforces: successfully completed jobs are kept at least as long as their transcripts
(and indefinitely as long as transcripts remain unlimited), IP address/user agent no longer than the
audit log, inactive accounts after 30 days at the earliest. Contradictory
`.env` values prevent the API, the worker and the migration from starting.

**Updating an existing installation:** If the database already has accounts at the update,
retention starts in mode `dry_run` (an explicit `off` stays `off`) and with the marker "preview
pending". As long as this marker is set, at most the preview runs, even if `RETENTION_MODE=on` is
set and retention is fixed to the `.env` with `RETENTION_LOCKED=true`. Only an admin clears it, by
setting the mode to `on` or by activating retention. "Reset to `.env` values" never switches
deletion on: from a lower mode, `on` becomes `dry_run` in the process.

**`RETENTION_LOCKED=true`:** The `.env` values always apply (config as code); changing and
resetting through the admin API are rejected with `409`. Activation after an update is still
required and is only possible if `.env` itself sets `RETENTION_MODE=on`.

Admin API (admin session, modifying calls with a CSRF token):

| Call | Effect |
|---|---|
| `GET /api/admin/settings` | configured periods, effective mode, `locked`, `preview_required`, `.env` values, pilot mode, the links to the privacy notice and legal notice (`privacy_url`, `imprint_url`, their `.env` values `privacy_url_env`, `imprint_url_env`, and `legal_links_locked`) |
| `PUT /api/admin/settings` | `{"retention": {…all periods…}, "pilot_mode": true, "privacy_url": "/datenschutz.html", "imprint_url": ""}`; every part optional; `mode: "on"` ends the pending preview; a link is refused with `422` if it is not allowed and with `409` while `LEGAL_LINKS_LOCKED=true` |
| `POST /api/admin/settings/retention/activate` | mode `on` and end of the pending preview |
| `POST /api/admin/settings/retention/reset` | apply the `.env` values (without switching deletion on) |
| `POST /api/admin/settings/retention/preview` | `{"retention": {…Fristen…}}` or `{}` (the configured ones): counts per step as if mode `on` were running, and the accounts affected by inactivity (at most 50, with e-mail address; only in the response, never in the log); changes nothing |
| `POST /api/admin/settings/retention/run` | "Run now": `202`; the maintenance service starts the run at the next poll (30 s), in the effective mode |
| `GET /api/admin/settings/retention/runs?limit=20` | run history (newest first), requested run, number of pending account deletions |
| `GET /api/admin/settings/retention/lifecycle` | desired lifecycle rule per area and whether the bucket has it (`ok`, `missing`, `drift`, `error`), read from MinIO at the time of the call |

Every change is recorded (`retention_policy_changed` with old and new values,
`pilot_mode_changed`, `legal_links_changed` with old and new links), and so is "Run now"
(`retention_run_requested`, only the mode). What pilot mode does is described in the next section.

**What users see:** As long as retention is active (mode `on`), the job list shows "deleted from …"
under the creation date, and the job page shows "Results available until" and "Entry will be
deleted" … "from …"; the date is a lower bound (deletion happens at the first run after it) and
follows the current periods. If retention has deleted the results, the job page shows the date
instead of the downloads. The account page summarises the periods and states from when an account
would be deleted if nobody signs in to it (`GET /api/auth/me`: `inactive_deletion_after`). The periods are
served publicly (without sign-in) by `GET /api/privacy/policy` (`active` is true only in mode
`on`); the page "Retention periods" (`/retention`, linked on the sign-in page and in the
footer) also shows them before sign-in. A download of deleted results or of a file missing from storage (for example because of
a lifecycle rule) responds with **`410 Gone`**; previously this gave `404`, a download URL that led
nowhere, or `500` in proxy mode.

**Rollback path** to the previous version: the cleanest way is the dump from before the update (see
"Restore"). Otherwise, first approve or reject waiting accounts and complete pending account
deletions (`make finish-erasures`), then, with the new image, run
`docker compose run --rm migrate alembic downgrade 0001` (0.2.0's revision), and only after that start
the old version.
The following applies:

- The migration aborts (and changes nothing) as long as an account is marked "Deletion in progress":
  the old version has nothing that could complete the deletion and would lose the
  marker.
- It deactivates accounts that are still awaiting approval; without the column `approval_status` they
  would be fully usable accounts under the old version.
- `0002` re-encrypts the TOTP secrets back to the old key, so that 2FA keeps working in the old
  version (with the same `app_secret_key`).
- Stored periods, pilot mode, the run log, activity timestamps and the erasure journal in the
  database are lost (`0007`; the file in the `erasurejournal` volume remains).
- `0006` cannot be undone: e-mail addresses in the audit log remain
  references, display names of SSO accounts remain empty.
- At its next start, the old `minio-init` creates the lifecycle rules with 3 and 30 days again:
  MinIO then deletes by age again, without a preview. The old `docker-compose.yml` does not know the
  `maintenance` service; `docker compose up -d --remove-orphans` removes it.
- The API and worker of the old version use the MinIO root credentials again. The service user
  remains in MinIO, unused (to remove it: `mcx admin user remove local …`, see "Secrets").

### Pilot mode: new SSO accounts only after approval

For running in pilot mode with an open identity provider (for example with self-registration): if
pilot mode is on, an SSO account that signs in **for the first time** gets the status
"Awaiting approval" (`approval_status = pending`). It can sign in and sees a waiting page
with the support address from `BRAND_SUPPORT_EMAIL` (without it, the note to contact the
administrators), "Check status" and "Sign out". For a waiting account, the API answers every call
with a session with `403` and `{"detail": "pending_approval"}` (header `X-Reason: pending-approval`);
the only exceptions are `GET /api/auth/me` (shows `approval_status`), `GET /api/auth/csrf` and
`POST /api/auth/logout`. Public calls without a session (`/api/branding`, `/api/auth/config`,
`/api/privacy/policy`) remain reachable. A waiting account can therefore neither upload nor
create jobs, export or delete its own account; admins handle access requests and deletion
(export and deletion in the user management).

**Not affected** are accounts that already existed before, accounts created while
pilot mode was off, local accounts (bootstrap admin, `create-admin`) and SSO accounts with a
role from `OIDC_ADMIN_ROLES`. An admin account is always approved: if a waiting account receives
the admin role at the identity provider, it is approved at its next sign-in (audit
`user_approved` with `via: oidc_admin_role`). This way, even an installation in
SSO-only operation does not lock itself out.

**Switching on and off:** under **Administration → "Pilot mode"** (takes effect immediately, audit
`pilot_mode_changed`) or with `PUT /api/admin/settings` and `{"pilot_mode": true}`. `PILOT_MODE` in
the `.env` is only the initial value (see above); even with `RETENTION_LOCKED=true` the switch can
still be changed. When it is switched off, waiting accounts keep waiting until an admin decides.

**Deciding:** The user management shows in its title how many accounts are waiting and (as long as
some are waiting) a filter "Awaiting approval"; the menu item "Administration" carries the same
number. Per account:

- **Approve**: The account can use the app immediately, without signing in again. A rejected
  account is reactivated in the process; a waiting account that an admin has deactivated stays
  deactivated.
- **Reject** (after confirmation): The account is deactivated (`approval_status = rejected`), its
  sessions end. It remains stored (e-mail address, SSO identifier) so that a new
  SSO sign-in is turned away (`/login?error=disabled`) instead of opening a new request;
  deletion is a separate step. The only way back is "Approve": the API rejects "Activate"
  for rejected accounts with `409`. A deleted SSO account, by contrast, is created anew at the next
  SSO sign-in and, in pilot mode, waits for approval again.
- An account whose deletion is in progress can be neither approved nor rejected (`409`); it remains
  locked until the deletion is complete.

| Call (admin session, modifying ones with a CSRF token) | Effect |
|---|---|
| `GET /api/admin/users?approval=pending` | only waiting accounts (including those whose deletion is in progress); without the parameter, all |
| `GET /api/admin/users/pending-count` | `{"pending": n, "pilot_mode": …}`: open requests (excluding accounts whose deletion is in progress) |
| `POST /api/admin/users/{id}/approve` | approve; audit `user_approved` (`target`, `via: admin`) |
| `POST /api/admin/users/{id}/reject` | reject (deactivate); only for waiting accounts, otherwise `409`; audit `user_rejected` |

Repeated calls change nothing and create no further audit entry. On the command line:
`make approve EMAIL=…` or `docker compose exec api python -m app.manage approve --email …` (audit
`user_approved` with `via: cli`); `make create-admin` also approves an account it promotes.
`python -m app.manage list-users` marks waiting and rejected accounts (`approval-pending`,
`approval-rejected`).

**E-mail to the admins:** If SMTP is set up (`SMTP_HOST` and `SMTP_FROM`), after a new request the
API sends every active admin with a confirmed address an e-mail with the number of open
requests and the link `…/admin?approval=pending`, without the name or address of the requesting person.
At most one such e-mail every 10 minutes (lock in Redis); further requests during that time
are included in the count of the next e-mail and shown in the user management. Only an e-mail
that went out starts the 10 minutes: if no admin had a confirmed address yet, nobody was waiting
any more or sending failed, the next request sends one. Without SMTP there
is no e-mail. A sending error does not affect the sign-in (log `approval_notification_failed`,
only the error type).

**Retention:** Waiting accounts count towards the period for inactive accounts like other user
accounts; rejected ones are deactivated and are not deleted by it. If you no longer need
them as a block, delete them in the user management.

### Only accounts with a specific role (`OIDC_REQUIRED_ROLES`)

Independently of pilot mode: `OIDC_REQUIRED_ROLES` (comma-separated list, default empty = off)
admits an SSO sign-in only if the access token carries one of these roles, counted as for
`OIDC_ADMIN_ROLES` (realm roles and roles of the client `OIDC_CLIENT_ID`; roles of the same name
from other clients do not count). A role from `OIDC_ADMIN_ROLES` is always sufficient, so that
admins do not lock themselves out. Without a matching role, the API redirects to
`/login?error=role` before an account is created or updated and before a session exists;
`login_failure` is logged with `reason: role_missing` (for a known account with its ID, otherwise
without an account and without an e-mail address). The check happens at sign-in and at every
renewal of the access token (at the latest after its lifetime, 5 minutes by default with
Keycloak): if the identity provider withdraws the role, the running session ends at the next
renewal; to lock the account out immediately, deactivate it here. Example: `OIDC_REQUIRED_ROLES=skriptor-user`, then `docker compose up -d api`.
Without *Full Scope Allowed*, a realm role only ends up in the token through a scope mapping: grant
roles other than `skriptor-admin` and `skriptor-user` first ("Hardening the bundled Keycloak",
"Roles in the token"), otherwise the API rejects every sign-in.

## Maintenance service & deletion runs

The `maintenance` service (same image as the API, command `python -m app.maintenance`, no
profile, only on the `data` network) puts retention into effect. It starts a run directly after
start-up and then every `RETENTION_INTERVAL_SECONDS` (default 3600 s, i.e. hourly). If admins change
the settings, it adjusts the buckets' lifecycle rules at the next poll (every 30 s; if a run is in
progress, directly afterwards), without waiting for the next run. A run holds a Postgres advisory
lock: if one is already running (for example through the CLI), the second is skipped and made up at
the next poll. After 10 minutes or on `docker compose stop`, a run finishes the current entry and
stops; the next run continues from there.

What a run does, in this order. **Time-based** steps delete only in mode `on`, only count in mode
`dry_run` (preview) and are skipped with `off`. The steps marked **always** are not part of
retention; they complete explicit deletions or end jobs that no worker is processing any more; they
run in every mode.

| Step | Mode | Effect |
|---|---|---|
| End stuck jobs | always | status "Failed" with a note, nothing is deleted in the process: "Waiting" (`pending`) for more than 1 h, "Queued" (`queued`) for more than 7 days, "Running" for longer than the hard task time limit (`MAX_AUDIO_SECONDS` + 40 min) plus 1 h, and every unfinished job older than 7 days plus three times that duration |
| Finish account deletions | always | phase 2 of all pending deletions (see "Deleting accounts") |
| Inactive accounts | time-based | accounts that have not signed in for `inactive_account_days` are deleted; never admins, never deactivated accounts (deactivating puts an account on hold) |
| Audit log | time-based | entries older than `audit_days` are deleted |
| IP/user agent in audit entries | time-based | IP address, user agent and request ID are removed from entries older than `audit_network_days` |
| 2FA setup | time-based | a 2FA secret that was not confirmed within one day is deleted |
| Source recordings | time-based | 10 min after the end of the job (with "Delete once the job has finished"; in mode `on` the worker already deletes them at the end of the job, and the run catches up on what failed then) or `media_max_days` after the job was created (seconds after the upload); never while an unfinished job uses the same file |
| Transcripts | time-based | `transcript_days` after the end of a successful job; the file name goes with them |
| Job entries | time-based | successful ones after `job_days`, failed and cancelled ones after `failed_job_days`, each counted from the end of the job, with all files |
| Orphaned objects | always | objects older than 24 h under `uploads/<konto>/<upload>/…` or `transcripts/<konto>/<auftrag>/…` that no job needs any more: account or job deleted, upload never turned into a job, or uploaded again after the source recording or the transcripts were deleted. Objects with a different key structure are left untouched. They are **held back** instead of deleted as long as the database has no account or no job, or if more than 20% of a bucket's objects (and at least 20) have no job (see below) |
| Lifecycle rules | always | see below |

No step touches the data of an unfinished job. Objects are deleted before the
database entries; if object storage cannot be reached, the entry remains, the
error is counted and the next run tries again.

**Orphaned objects and a wrong database.** "No job needs it" is only true if the
database is the right one. After a loss of `pgdata` (empty schema, at most the
bootstrap admin), every recording and every transcript would look orphaned; after an older dump,
the files of all newer jobs would; and MinIO is not in any backup. That is why the step first
lists each bucket completely and deletes nothing as long as the database has no account or no
job, or more than 20% of the listed objects (and at least 20) have no job. The
run then counts an error with "held back" and the number under `orphan_uploads_held` or
`orphan_transcripts_held`, and the admin area explains this in the run history. Only once it is
certain that the database is right: `make retention-run FORCE_ORPHANS=1` (`retention run --force-orphans`)
deletes them as a one-off.

**Lifecycle rules (MinIO ILM)** are the safety net in case the maintenance service is down. The
app manages them itself (`minio-init` no longer creates any): per bucket, one rule
`skriptor-retention-uploads` (prefix `uploads/`) and one `skriptor-retention-transcripts` (prefix
`transcripts/`), even if both areas use the same bucket.

- Uploads: `media_max_days` + 7 days, but at least the longest time a job can remain unfinished,
  plus the waiting time until the job and two run intervals (11 days with the default
  values). This way the rule never deletes the file of a job that is still waiting or running, as
  long as the maintenance service is working. If it is down for longer, a job that has been waiting
  that long can fail with "Datei konnte nicht aus dem Objektspeicher geladen werden" ("file could
  not be loaded from object storage").
- Transcripts: `transcript_days` + 7 days, so the app always deletes first.
- Period `0` (unlimited): no rule for that area.
- Outside mode `on` (preview, pending preview after an update, `off`), the
  service removes all rules of both buckets: nothing disappears before an admin activates retention.

The app replaces the entire lifecycle configuration of these buckets: **rules created by hand
are lost.** If you need your own rules, create them in other buckets. Every run records the state
of each area (`ok`, `missing`, `drift`, `error`).

**Run log:** Every run writes a row to `retention_runs` (trigger, mode, counts,
errors as fixed English texts; never object keys, file names or e-mail addresses). Runs that
changed nothing and had no error (including pure previews) are kept for 7 days, the others for at
least 90 days or as long as the audit log (unlimited if `audit_days` = 0). If a
run changed or deleted something, or if something failed, it also writes the
audit event `retention_run` (counts only, without actor and IP address).

In the admin area, "Runs" shows this log (trigger, mode, what was deleted or only
counted, errors) and starts a run with "Run now"; if a request waits for longer
than two minutes, it points out that the `maintenance` service is probably not running.

CLI (in the api container, the same lock as the service):

```bash
make retention-preview          # counts what a run would delete with the configured periods
make retention-run              # one run now, in the effective mode (preview: count only)
make retention-run DRY_RUN=1    # count everything only, change nothing (no lifecycle rules either)
make retention-run FORCE_ORPHANS=1  # also delete held-back orphaned objects (see above)
docker compose logs maintenance
```

`retention run` exits with code 1 if another run currently holds the lock or a step
had errors. Settings: `RETENTION_INTERVAL_SECONDS` (60 … 604800), `RETENTION_BATCH_SIZE`
(entries or objects per batch, 1 … 5000, default 200), `MAINTENANCE_MEM_LIMIT` (default
`256M`). The service's health check tests a heartbeat file in `/tmp`, which the service renews at
every poll and, during a run, between entries.

In addition, once a day (the first time directly after it starts) the service asks Redis to
rewrite the append-only file (`BGREWRITEAOF`). Otherwise the AOF contains every write command since
the last rewrite, including sessions that expired or were deleted long ago, lockout counters and
queue messages; Redis only rewrites it on its own once it has doubled in size, which rarely happens
on small installations. If this fails (for example because a rewrite is already in progress),
it is noted in the log, and the next attempt follows the next day.

Finally, the service maintains the **erasure journal** (see "Backups"): at every poll it appends new
entries to the file in the `erasurejournal` volume; once a day (the first time directly after it
starts) it removes entries older than the backup window plus 7 days, and it warns in the log
if the journal names accounts or jobs that exist again (after a restore).

**After the update** (migrations `0002` to `0007`, new service): If the installation already had
accounts, retention starts in preview (`0003`). In the process, the service removes the old
lifecycle rules from `minio-init` (uploads after 3, transcripts after 30 days). **Until an admin
activates retention, nothing expires at all any more:** source recordings of finished jobs and
transcripts are kept indefinitely, whereas before the update they disappeared after 3 and 30 days
respectively. So check the preview soon and activate retention. In every mode, however, the
service carries out the steps marked "always": it ends stuck jobs, completes pending account
deletions and removes orphaned objects, for example files of accounts and jobs that earlier versions
left behind in storage on deletion. Before activating, use "Calculate preview" in the
admin area (or `make retention-preview`) to check what the periods would delete.

## Deleting accounts

"Delete" in the user management (`DELETE /api/admin/users/{id}`) deletes an account with all its
jobs, uploaded files and transcripts. Users can delete their own account on the account page
("Delete account", `DELETE /api/account`, see below). Both run in two
phases, so that no worker loses the data in the middle of a job:

1. **Lock:** The account is deactivated and marked "Deletion in progress". It can no longer
   sign in (password and SSO), open sessions end, and it cannot be reactivated,
   changed or promoted via `create-admin`. Waiting jobs are cancelled,
   running ones receive the cancel signal (the worker checks it between its steps).
2. **Delete**, as soon as no job of the account is running any more: files in object storage
   (`uploads/<id>/`, `transcripts/<id>/`), then the account, jobs and transcript entries.
   Audit entries of the account are kept as events (type, time, account UUID) but lose
   IP address, user agent, request ID and e-mail address; this also applies to entries without an actor
   (e.g. blocked sign-in attempts) with the account's current or an earlier address.
   Lockout and hourly counters in Redis are removed. `user_deletion_requested` (who, when) and
   `user_deleted` (account UUID, number of jobs) are logged, without an
   e-mail address.

If nothing is running, the API responds with `204` and the deletion is complete. Otherwise it responds
with `202` and `{"status": "pending", "reason": …}`:

| `reason` | Meaning | Completion |
|---|---|---|
| `active_jobs` | a job is still running | automatically, as soon as the worker finishes it |
| `storage` | object storage or Redis not reachable; nothing was deleted | "Retry deletion" or `make finish-erasures` |
| `last_admin` | there would be no active admin left afterwards | try again after creating another admin |
| `busy` | another process is currently completing the same deletion | try again |

A job that has counted as "Running" for longer than the hard time limit of a task (`MAX_AUDIO_SECONDS` + 40 min) plus
one hour has no worker any more (for example after a crash) and no longer holds up the
deletion. The maintenance service completes pending deletions at every run;
`make finish-erasures` (`python -m app.manage finish-erasures`) does so immediately for all where
it is possible; `list-users` marks them with `deletion-pending`. Deletions do not depend on the
retention mode (not even with `off` or `dry_run`).

Limits: The account at the identity provider remains; if the person signs in again via SSO,
a new, empty account is created. You block access at the identity provider or here with
"Deactivate". An upload URL issued before the deletion remains valid until it expires
(`UPLOAD_URL_TTL`, default 1 h); a browser upload still running at that point stores its file
under `uploads/<id>/`. The maintenance service removes it as an orphaned object once it is older
than 24 h (at the first run after that, in every mode). Copies in backups remain until the backups
rotate; after a restore, `make erasure-replay` deletes the account again (see "Backups",
"Erasure journal").

When a single job is deleted, the API first removes its files and then the
entry; if object storage cannot be reached, it responds with `503` and the job
remains.

Migration `0004` adds `users.deletion_requested_by` (who initiated the deletion);
`alembic downgrade 0003` removes the column again.

### Self-deletion (account page)

The account page offers "Delete account": final, without a waiting period and without undo (the
account is locked immediately; deletion happens as above once no job is running any more). The dialog advises exporting the data first and, for SSO accounts,
points out that the account at the identity provider remains. To confirm, the person types their
e-mail address and signs in again:

- **Local accounts:** password, plus a code if 2FA is active. Failed attempts count towards the
  account lockout as at sign-in.
- **SSO accounts:** a sign-in at the identity provider no more than 15 minutes ago
  (claim `auth_time` in the ID token). Otherwise the page sends the person to the
  IdP via "Sign in at … again", with `prompt=login` and `max_age=0`, and afterwards back to the dialog. Keycloak supports
  both and returns `auth_time`. An external IdP that ignores `prompt=login` or does not return
  `auth_time` prevents self-deletion (the page reports "not confirmed"); in that case
  an admin deletes the account.

The last active admin cannot delete their own account (`409`); appoint another admin
first. Response `200` (`status: deleted`) or, while a job is still running, `202`
(`status: pending`, as above); in both cases all sessions of the account end, and the page
switches to the sign-in or to the sign-out at the IdP. `user_deletion_requested`/`user_deleted`
with `by: self` are logged.

## Access requests and data export

"Export my data" on the account page downloads a ZIP archive with everything Skriptor stores about
the account (Art. 15/20 GDPR (German: DSGVO)):

| File | Content |
|---|---|
| `account.json` | account data: e-mail, role, sign-in method, SSO identifier, timestamps (creation, last sign-in/activity), 2FA on/off, notifications, lock and deletion status |
| `jobs.json` | all jobs with file name, status, settings, language, error message, timestamps, deletion dates and list of transcripts |
| `transcripts/<Auftrag>/result.<Format>` | the transcripts still stored |
| `audit_events.json` | audit entries that the account itself triggered, with IP address and user agent, as far as still stored |
| `account_events.json` | actions of admins on the account (event, time, details), without admin identity and network data |
| `README.txt` | description in German and English, missing transcripts |

Not included: source recordings, password hash and 2FA secret, and also IP address and user agent
for failed sign-ins and lockouts (`network_data_withheld: true`). These may come from
third parties who entered the account's e-mail address; whether and how they are disclosed in an
access response is decided by the operator case by case (directly in `audit_events`). A transcript that
is missing from object storage or cannot be read is listed in `jobs.json` under `unavailable` and in
`README.txt`.

For admins, every row of the user management has "Export data"
(`POST /api/admin/users/{id}/export`). This is the route for access requests that reach the
operator, and for accounts that cannot sign in themselves (deactivated, pending deletion).

Technical details: `POST` (session + CSRF) issues a one-time link valid for 60 s, which the browser
loads immediately; a link from a third-party page therefore does not trigger an export. Limit: 5 exports per
hour and account, 30 per hour and admin. The archive is created while it is sent, without a temp file on
the `apicache` volume. Every export is logged as `data_exported` (number of jobs and
transcripts; for an admin export with `target`).

## Data minimisation: logs, audit log, telemetry

**Logs.** Container logs are only rotated by size; no retention period applies there.
That is why the API and the worker do not write any personal data into them that they do not need:

- No access log from uvicorn (`--no-access-log` in the image; the app additionally switches off the
  `uvicorn.access` logger in case someone starts the API differently). It contained the client IP
  and the full URL including the query (object keys, OIDC `code`/`state`, export token). Instead,
  the API writes one line `http_request` per request with method, route template (e.g.
  `/api/jobs/{job_id}`, without IDs and query), status and duration; none for health and metrics requests.
- The log line `audit` contains neither IP address nor user agent (these are only in the audit entry,
  until the IP-address period removes them) and e-mail addresses only as a reference (`email_ref`).
- Caddy writes one line per request without query string and without headers, the client IP only as a
  network prefix (section "Logs").
- `bootstrap_admin_created` names the account ID instead of the address, `notification_sent` no longer
  names the recipient.
- Older log lines remain until Docker rotates them away (`docker compose logs` still shows them).

**Audit log.**

- E-mail addresses appear in audit entries only as a pseudonymous reference `email_ref` (HMAC of the
  normalised address with a key derived from `app_secret_key`), including addresses without an
  account that someone typed in at sign-in. For an investigation:
  `make audit-ref EMAIL=…` (or `docker compose exec api python -m app.manage audit-ref --email …
  [--list]`) computes the reference and lists the matching entries. If `app_secret_key` is changed,
  older references no longer match. The same applies to the login lockout in Redis: its key
  is `lockout:<referenz>`, no longer the address.
- The client IP is stored in full and removed after `audit_network_days` (retention). With
  `AUDIT_TRUNCATE_IP=true` the API stores only the network from the outset (IPv4 /24, IPv6 /48);
  attacks from individual addresses can then no longer be told apart.
- The API adopts a client's `X-Request-ID` as `correlation_id` only if the header was sent exactly once
  and looks like an ID (8–64 characters from `A-Za-z0-9._:-`, for example a UUID or a
  W3C `traceparent`); otherwise the request gets a random UUID. All audit entries of a
  request carry the same ID.
- Additionally audited: the creation of accounts (`user_created` with `via`: `bootstrap`, `cli`,
  `oidc`), promotion, reactivation and password via `create-admin` (`role_changed`,
  `user_disabled`, `password_changed`, each with `via: cli`) and the download of another user's
  transcript by an admin (`foreign_artifact_accessed` with job, owner and format).

**SSO accounts** no longer store a display name from the IdP (the web interface never showed it);
only the issuer, the subject, the verified e-mail address and the role are taken over. The scope
`profile` in `OIDC_SCOPES` (default `openid profile email`) is therefore dispensable; it remains the
default because some IdP clients are configured for it. Optionally set `OIDC_SCOPES=openid email`;
Keycloak usually still includes `profile` as a default client scope, but the app does not evaluate
the information from it.

**Worker telemetry.** Both workers (`worker`, `worker-gpu`) set the following; the last row is not
about telemetry but keeps code from the Hub out of the worker:

| Variable | Effect |
|---|---|
| `PYANNOTE_METRICS_ENABLED=false` | otherwise pyannote.audio 4.0.7 sends usage metrics to `otel.pyannote.ai` (loading of model and pipeline; for speaker recognition, the duration of the recording and the numbers of speakers) |
| `OTEL_SDK_DISABLED=true` | the OpenTelemetry SDK (a dependency of pyannote) creates only empty tracers and therefore exports nothing |
| `HF_HUB_DISABLE_TELEMETRY=1`, `DO_NOT_TRACK=1` | no usage reports from huggingface_hub; model downloads keep working |
| `USE_HUB_KERNELS=NO` | otherwise transformers (5.25 and later) may fetch compiled kernels from Hugging Face Hub repositories (`kernels-community/*`) and run them in the worker, unhashed; with it, models run on transformers' own torch code, as before 5.25 |

The worker code sets the same values as defaults in case a worker starts without Compose; an
explicitly set value takes precedence. Checked against the source code of pyannote.audio 4.0.7,
opentelemetry-sdk 1.45.3 and transformers 5.25.1 (the versions in use).
Model downloads from the Hugging Face Hub remain outbound connections.

**Temporary files.** Copies of recordings left behind by a process that was killed hard
(OOM kill, hard time limit, container stop) are removed by:

- the API at startup, from `UPLOAD_TMPDIR` (volume `apicache`), if older than 6 h;
- the worker when a worker process starts, from `TMPDIR` (`/models/tmp`), if older than the hard
  task time limit plus 1 h.

Only files `tmp*` directly in the directory, never subdirectories (caches of the ML libraries).

## Backups

The `backup` profile starts the `pg-backup` service (image `skriptor/backup`, built from
`backup/`). At start and then every `BACKUP_INTERVAL_SECONDS` (default 86400, i.e. daily) it
writes a **set** to `./backups/`. All files of a set carry the same timestamp (UTC):

| File | Content |
|---|---|
| `whisperx-<ts>.dump.age` | App database (`pg_dump -Fc`) |
| `keycloak-<ts>.dump.age` | Database of the bundled Keycloak, only with `BACKUP_KEYCLOAK_DB=true` |
| `minio-transcripts-<ts>.tar.zst.age` | Bucket `transcripts` (the transcripts), tar + zstd |

Alongside them is `erasure-journal.jsonl`, the copy of the erasure journal (see "Erasure journal").

**Retention:** Of each kind, the newest `BACKUP_KEEP` files are kept (default 14), plus all files
of the `BACKUP_KEEP` newest **complete** sets. If one part fails over many runs (e.g. MinIO not
reachable), the remaining parts thus do not rotate out the last complete set; during that time
`./backups` grows to up to twice its size. A `BACKUP_KEEP` or `BACKUP_INTERVAL_SECONDS` that is not
a whole number from 1 upwards (this includes values with a leading zero, such as `00` or `014`) makes the
service exit with an error message instead of deleting backups.

**Not backed up:** the `uploads` bucket (source recordings, needed only until the end of the job),
Redis (sessions, rate limits, queue), the model cache, Caddy certificates and the `erasurejournal`
volume (only its copy, see above). Store `secrets/` and `.env` separately and securely: without the
**original** `secrets/app_secret_key` the TOTP secrets of a restore are unreadable
(see [Secrets](#secrets)).

**Encryption:** Every file of a set is encrypted as it is written, with
[age](https://age-encryption.org) for the public keys in `BACKUP_AGE_RECIPIENTS` (post-quantum
keys `age1pq1…`, which `age-keygen` creates since age 1.4, or classic X25519 keys;
ChaCha20-Poly1305); plaintext never lands in `./backups/` (exception: the copy of the erasure
journal, only UUIDs and timestamps). The server needs only the public key. Do **not store the
private key on the server**: whoever has it can read all backups; without it, none can be restored
any more. Several recipients are possible (e.g. an admin and a copy in the safe, separated by
spaces). The age in the image (1.4) warns in the log about every file it encrypts to a classic key,
and later versions will refuse such keys, so the service would no longer start: switch to a
post-quantum key (its public key replaces the old one in `BACKUP_AGE_RECIPIENTS`) and keep the old
private key until the last set encrypted to it has been rotated out.
Without a valid `BACKUP_AGE_RECIPIENTS` the service does not start (restart loop with a
message in the log); it never backs up unencrypted. It reads the bucket with the app's MinIO service
user, not with the root credentials. For the bucket archive it first copies the objects unencrypted
into a working directory **inside the container** (`/tmp/bucket.*`, with the MinIO client's
configuration including the service user's keys) and deletes it after this part and on an abort.
`/tmp` is a tmpfs: the copy exists only in memory and is gone at the latest when the container
stops. Plan for memory the size of the bucket.

```bash
# 1. Generate a key pair on an admin machine (package "age"):
age-keygen -pq -o skriptor-backup-key.txt  # age 1.3 or later, prints "Public key: age1pq1…"
#    Without a local age, use the image; afterwards fetch the file from the server and delete it there:
#    docker compose build pg-backup && docker compose run --rm --no-deps -T pg-backup age-keygen > skriptor-backup-key.txt
# 2. In .env: add "backup" to COMPOSE_PROFILES, BACKUP_AGE_RECIPIENTS=age1…, with the bundled
#    Keycloak also BACKUP_KEYCLOAK_DB=true. Then build and start only this service:
docker compose build pg-backup && docker compose up -d pg-backup
docker compose ps pg-backup                        # "(healthy)" after the first run
docker compose logs pg-backup | grep -E 'backup ok|BACKUP FAILED'
docker compose exec pg-backup skriptor-backup once # write a set immediately, e.g. before updates
```

- **Errors are visible:** `BACKUP FAILED: <Teil>` in the log. After a failed run, or if no run has
  been complete for 2 intervals + 1 h, the container becomes `unhealthy` at the next health check
  (every 5 min). In the first hour after the start Docker shows `starting` instead; a failed first
  run therefore only shows up there afterwards, in the log immediately. This is only a signal: a
  monitoring system must poll it (e.g. `docker ps --filter health=unhealthy`). Each file is created
  as `.part` and renamed only after success; a failed part thus leaves no file that counts as a
  backup.
- **Stopping during a run** (`docker compose stop`, updates): the step currently running (a dump or
  the bucket copy) runs to completion, the rest of the run is skipped, and the working directory is
  deleted. If the step takes longer than 1 min (`stop_grace_period`), Docker kills the service; the
  working directory then disappears with the tmpfs, and the next start cleans up the `.part` files
  in `./backups`.
- **Same host:** `./backups` sits next to the data. Only an off-site copy protects against disk
  failure, host loss or ransomware. Since the sets are encrypted, `./backups` can go unchanged to a
  NAS or S3 storage, e.g. via cron and `rsync`/`rclone`. There, that storage's own retention period
  applies (see below, `ERASURE_JOURNAL_DAYS`).
- **Older versions** wrote unencrypted `whisperx-<ts>.dump`. These are no longer rotated, and the
  service warns at every run. Delete them after the first encrypted set (`sudo rm backups/*.dump`).

**Deleted data in backups.** A set contains everything that was in the app database and in the
`transcripts` bucket at its time (with `BACKUP_KEYCLOAK_DB=true` also the Keycloak accounts),
including accounts, jobs, transcripts and audit entries that were deleted afterwards, until it is
rotated out: as a rule after `BACKUP_KEEP` × `BACKUP_INTERVAL_SECONDS` (default 14 days). If a part
fails over several runs, older complete sets stay correspondingly longer ("Retention"); in that
case fix the failure. The app reads both values (they are set in `backend_env` as well as in the
`pg-backup` service) and shows the window in the admin area under "Retention & deletion" → "Backups"; if it is
longer than the audit log (`audit_days`), the card warns. Then lower `BACKUP_KEEP` or state the
longer period in the privacy notice ([PRIVACY.md](PRIVACY.md)).

### Erasure journal

So that a restore does not permanently bring back deleted accounts and jobs, the **erasure
journal** records every deletion as a UUID (no e-mail address, no file name;
`app/privacy/journal.py`):

- in the `erasure_journal` table, in the same transaction as the deletion: phase 2 of an account
  deletion (which covers the account's jobs), the deletion of a job by a user or admin, and
  deletions of job entries when their period expires. It is not part of the audit log, so the audit-log
  period does not delete it;
- in the file `erasure-journal.jsonl` outside the database: the maintenance service appends new
  entries at every poll (every 30 s) to the file in the `erasurejournal` volume
  (`/var/lib/skriptor/journal`, `ERASURE_JOURNAL_DIR`). If the `backup` profile is running,
  `pg-backup` copies it after every dump of the app database, and every 5 minutes between runs, to
  `./backups/erasure-journal.jsonl`, i.e. next to the sets (unencrypted, only UUIDs; readable by
  everyone so that `make erasure-replay FILE=…` can read it without root).

An entry is kept as long as a set from before the deletion is **as a rule** still in `./backups`:
the backup window plus 7 days (default 21 days), in the table and in the file. The journal does not
cover older sets: deletions made shortly after such a set are already forgotten, so after
its restore those accounts and jobs would come back without `erasure-replay` deleting them again.
Such sets arise when a part fails over many runs (the newest complete sets then stay longer, see
"Retention"; from about 7 days of failure they are older than the journal), and through off-site
copies. In that case set `ERASURE_JOURNAL_DAYS` (days, `0` = automatic) correspondingly higher in
good time: it only affects entries that still exist. `restore-probe` warns about a set that is
older than the journal.
Migration `0007` creates the table and imports the deletions that the audit log still records
(`user_deleted`, `job_deleted`, provided the account or job no longer exists).

### Restore probe

`restore-probe` decrypts a set and restores it into a throwaway PostgreSQL **inside the
container**; the running stack is left untouched. The private key comes in via stdin and stays in
the container (in the tmpfs) only for the duration of the probe.

```bash
make restore-probe KEY=/path/to/skriptor-backup-key.txt                   # newest complete set
make restore-probe KEY=/path/to/skriptor-backup-key.txt TS=20260101-030000 # specific set
# without make (the throwaway PostgreSQL runs as user postgres; for that the one-off
# container needs three capabilities that the service itself does not have):
docker compose run --rm --no-deps -T --cap-add CHOWN --cap-add SETUID --cap-add SETGID \
  pg-backup restore-probe < /path/to/skriptor-backup-key.txt
```

```
Restore probe of backup set 20260101-030000 in /backups
  app database           OK  revision 0007; 12 users, 340 jobs, 1210 artifacts, 5230 audit events
  Keycloak database      OK  2 realms, 14 users
  bucket transcripts     OK  1180 objects; 30 of 1210 artifact files missing
RESTORE PROBE OK: set 20260101-030000
```

The probe checks: decryption and integrity (age, zstd), the complete restore of each database in
**one** transaction (abort at the first error), the Alembic revision and row counts, the Keycloak
realms, and which transcript files recorded in the app DB are missing from the archive. Missing
files are normal when the bucket's lifecycle rule has already deleted them but the rows still
exist, and for jobs that were deleted during the run (the bucket copy skips such objects); if the
number jumps suddenly, investigate. Every error ends with `RESTORE PROBE FAILED: …` and exit code 1.
Without `TS` the probe takes the newest **complete** set and names the newer sets it skipped.
Recommendation: after setup and then regularly (e.g. quarterly), with the key from safe storage;
this also proves that this key still matches. On another host: copy `backup/` and `./backups` there,
then `docker build -t skriptor/backup:probe backup/` and
`docker run --rm -i -v "$PWD/backups:/backups:ro" skriptor/backup:probe restore-probe < key.txt`.

### Restore

Further cases (unencrypted dumps, Keycloak dumps without `BACKUP_KEYCLOAK_DB`, total loss):
[RUNBOOKS.md](RUNBOOKS.md#recovery).

Only in a maintenance window, and only after a successful restore probe of the set. If the probe
reports `WARNING: set … is … days old`, the set is older than the erasure journal ("Erasure
journal"): accounts and jobs deleted in the first days after it would come back, and
`erasure-replay` would not delete them again. In that case take a newer set. Take the app DB,
Keycloak DB and bucket from **the same set**: SSO accounts are tied to Keycloak's issuer and
`sub`. Restore only into the same or a newer Skriptor version (`migrate` upgrades the schema;
there is no downgrade). The commands read the database, role and bucket from the containers'
environment (`POSTGRES_DB`, `POSTGRES_USER`, `MINIO_BUCKET_TRANSCRIPTS`).

**After a loss of `pgdata`** (volume recreated, Postgres reinitialised, wrong `POSTGRES_DB`): keep
the `maintenance` service stopped (`docker compose stop maintenance`) until the right set has been
restored. Its runs do hold back orphaned objects as long as the database has no accounts or no jobs
(see "Maintenance service & deletion runs"), but the `uploads` bucket and all objects created after
the set are in no backup: whatever it deletes there is gone for good.

1. **Beforehand**, while the database is still readable, back up the journal and the current state:
   `make erasure-export` (writes `backups/erasure-export-<Zeit>.jsonl`; or
   `docker compose exec -T api python -m app.manage erasure-journal export > datei.jsonl`) and
   `docker compose exec pg-backup skriptor-backup once` (rollback path). If the database is already
   lost, the journal file in the volume and its copy in `./backups` are enough.
2. Stop the services that write or delete:
   `docker compose stop caddy api maintenance worker worker-gpu keycloak pg-backup`.
3. Recreate the app DB, restore the dump in one transaction and bring it up to date:

   ```bash
   TS=20260101-030000; KEY=/path/to/skriptor-backup-key.txt
   docker compose run --rm --no-deps -T -e TS=$TS pg-backup bash -euo pipefail -c '
     cat > /tmp/key; export PGHOST=postgres PGUSER="$POSTGRES_USER" PGPASSWORD="$(cat /run/secrets/postgres_password)"
     dropdb --force "$POSTGRES_DB"; createdb -T template0 "$POSTGRES_DB"
     age -d -i /tmp/key /backups/whisperx-$TS.dump.age |
       pg_restore -d "$POSTGRES_DB" --exit-on-error --single-transaction
   ' < "$KEY"
   docker compose run --rm migrate
   ```

   With a restricted DB role (`POSTGRES_APP_USER`), also pass `--no-privileges` to `pg_restore`;
   `migrate` then grants the role's privileges again ("Restricted DB role"). The database is
   recreated because `pg_restore --clean` only removes what is in the dump: if the dump is from
   before an update, the tables of the newer migrations would remain, and `migrate` would abort (the
   API and the maintenance service then do not start). `migrate` brings an older dump up to date: a
   dump from before the update to this version comes back with "preview pending" (`0003`; nothing
   is deleted by period until an admin activates retention), and `0007` imports the deletions
   recorded in its audit log into the journal. If the restore fails after `dropdb`, repeat the step
   with the set written in step 1.
4. Keycloak DB (bundled Keycloak only), likewise:

   ```bash
   docker compose run --rm --no-deps -T -e TS=$TS pg-backup bash -euo pipefail -c '
     cat > /tmp/key; export PGHOST=keycloak-db PGUSER=keycloak PGPASSWORD="$(cat /run/secrets/kc_db_password)"
     dropdb --force keycloak; createdb -T template0 keycloak
     age -d -i /tmp/key /backups/keycloak-$TS.dump.age | pg_restore -d keycloak --exit-on-error --single-transaction
   ' < "$KEY"
   ```

5. Restore the transcripts (adds and overwrites, deletes nothing in the bucket):

   ```bash
   docker compose run --rm --no-deps -T -e TS=$TS pg-backup bash -euo pipefail -c '
     cat > /tmp/key; mkdir /tmp/r; B=$MINIO_BUCKET_TRANSCRIPTS
     age -d -i /tmp/key /backups/minio-$B-$TS.tar.zst.age | zstd -dc | tar --no-same-owner -C /tmp/r -xf -
     printf "%s\n%s\n" "$(cat /run/secrets/minio_access_key)" "$(cat /run/secrets/minio_secret_key)" |
       mcli --config-dir /tmp/.mcli alias set local http://minio:9000 --api S3v4 >/dev/null
     mcli --config-dir /tmp/.mcli mirror --overwrite --quiet "/tmp/r/$B" "local/$B"
   ' < "$KEY"
   ```

6. Jobs that were open at backup time are no longer in any queue; mark them as failed:

   ```bash
   docker compose exec -T postgres sh -c \
     'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -c "$1"' sh "UPDATE jobs
     SET status = 'failed', stage = 'failed', finished_at = now(), updated_at = now(),
         error = 'Durch eine Datenwiederherstellung abgebrochen. Bitte erneut starten.'
     WHERE status IN ('pending', 'queued', 'running')"
   ```

7. Check retention without starting the service: the restored database brings its own settings
   (such as preview mode or other periods).
   `docker compose run --rm --no-deps maintenance python -m app.manage retention preview` shows the
   mode and the counts.
8. Replay the deletions, counting first, then executing:

   ```bash
   make erasure-replay DRY_RUN=1
   make erasure-replay FILE=backups/erasure-export-<Zeit>.jsonl   # export from step 1, if present
   ```

   Without `FILE` the command reads the maintenance service's journal file; with `FILE`, the export
   as well (likewise a copy from `./backups`). It adds missing entries to the table and deletes
   every account and every job from the journal that exists again: accounts through the normal
   two-phase deletion (`deletion_requested_by: restore`, audit `user_deletion_requested` and
   `user_deleted` with `by: restore`), jobs with their objects, which includes the transcripts
   restored in step 5. It records `erasure_replayed` with counts. Exit code 1 if something remained
   open: an account with a running job (the maintenance service completes its deletion) or the last active
   admin (create another admin first, then run it again).
9. **Only now** start all services: `docker compose up -d`. The maintenance service's first run
   follows immediately. It removes the MinIO objects of all jobs created **after the set**: the
   database no longer knows them, nobody can retrieve them, and even a newer set restored later
   would not bring them back. If they are more than 20% of a bucket's objects (and at least 20), it
   holds them back and reports "held back" in the run history; then check that the right set has
   been restored, and only after that run `make retention-run FORCE_ORPHANS=1`.

Afterwards check: local sign-in with TOTP (proves the matching `app_secret_key`), SSO sign-in of an
existing account, loading the job list and a transcript. The maintenance service deletes restored
transcripts according to the periods of their jobs; the bucket's lifecycle rule (fallback) starts
counting again for them from the time they were restored.

The replay never runs by itself: if you are restoring a set precisely to undo an accidental
deletion, remove that account or job from the journal before step 8 (maintenance service still
stopped, as it writes the same file): `make erasure-forget ID=<UUID>` (or
`docker compose run --rm --no-deps maintenance python -m app.manage erasure-journal forget --id …`)
removes the entry from the table and the file; from an export or the copy in `./backups`, delete the
line by hand (the copy belongs to root: use `sudo`, or a separate copy of your own that you then
pass as `FILE`). After the restore the database itself provides the UUID, for example
`docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"' sh "SELECT id FROM users WHERE email = '…'"`.
If the maintenance service finds, at start (and daily thereafter),
accounts or jobs that the journal lists as deleted, it writes the warning
`erasure_journal_replay_needed` with their count to the log (`docker compose logs maintenance`).

`erasure-replay` and `erasure-forget` run in a one-off container of the `maintenance` service
(`docker compose run --rm --no-deps`), because only that service has the journal file mounted; the
service itself and its runs stay off meanwhile. Without the file, only the database's entries and
those passed with `--file` count. If the journal file is missing (volume recreated), the service
writes all entries of the table into it again at the next poll (`erasure_journal_file_recreated` in
the log).

## E-mail notifications (optional)

As soon as `SMTP_HOST` **and** `SMTP_FROM` are set, the worker e-mails the job owner when a
transcription that ran longer than `NOTIFY_MIN_SECONDS` (default 120 s) has finished. Relevant
`.env` keys:

```
SMTP_HOST=              # empty = notifications off
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=          # empty = secrets/smtp_password (Docker secret); otherwise protect .env (chmod 600)
SMTP_FROM=skriptor@example.com
SMTP_STARTTLS=true
SMTP_SSL=false
NOTIFY_MIN_SECONDS=120
NOTIFY_INCLUDE_FILENAME=false   # true = file name of the recording in subject and text
```

Sending is best effort: if it fails, this is logged (only the job ID and the error type, never the
recipient address), and the job is not affected.

Designed to be sparing with data (the e-mail leaves the app's sphere of control; relays and
mailboxes keep it):

- Content: status and a link to the job. The recording's file name only with
  `NOTIFY_INCLUDE_FILENAME=true`; never transcript text.
- Recipients: only accounts with a confirmed address (`email_verified`; for SSO accounts only as
  long as the IdP reported the stored address as verified at the last sign-in; SSO accounts without
  a confirmed address have a placeholder address `…@sso.local` and receive nothing) that have not
  switched the e-mails off. Deactivated accounts and accounts pending deletion receive none.
- Switching off: each person can switch the e-mails off on the account page ("Notifications")
  (`PATCH /api/account/preferences`, `notify_on_completion`). The switch appears only when SMTP is
  configured.

**TLS:** `SMTP_STARTTLS=true` (submission, usually port 587) or `SMTP_SSL=true` (implicit TLS,
usually port 465; takes precedence over `SMTP_STARTTLS`). In both cases the worker and the API
(approval e-mails in pilot mode) verify the relay's certificate against the image's system CAs
(package `ca-certificates`) and the host name against `SMTP_HOST`; TLS 1.2 and later is allowed.
`SMTP_HOST` must therefore appear in exactly that form in the certificate (Subject Alternative
Name); an IP address or an internal alias that is not listed there fails. Self-signed certificates
and certificates from a private CA are rejected. If the server does not offer STARTTLS despite
`SMTP_STARTTLS=true`, sending aborts instead of continuing unencrypted. Authentication
(`SMTP_USER`/`SMTP_PASSWORD`) and the e-mail go only over the verified connection. Rejected
connections appear as `notification_failed` in the worker log or `approval_notification_failed` in
the API log, with the error type (`SSLCertVerificationError` for an unknown CA or a wrong host name,
`SMTPNotSupportedError` when STARTTLS is not offered). With `SMTP_STARTTLS=false` and
`SMTP_SSL=false` everything, including the credentials, goes over the network unencrypted; use this
only for a relay in the same trusted network.

## Observability

The `observability` profile starts Prometheus, which scrapes the API internally at `/api/metrics`
(blocked at the edge, so not public) and evaluates the alert rules from `observability/alerts.yml`.
Every scrape reads Postgres and the Celery broker in Redis; if either is missing, the scrape fails.

| Metric | Meaning |
|---|---|
| `whisperx_users_total` | Number of accounts |
| `whisperx_jobs_total{status}` | Jobs per status; every status appears, even with 0 |
| `whisperx_job_oldest_age_seconds{state="waiting"}` | Age of the oldest waiting job (`pending`/`queued`) since creation; 0 = none |
| `whisperx_job_oldest_age_seconds{state="running"}` | Runtime of the oldest running job since its start; 0 = none |
| `whisperx_job_time_limit_seconds` | hard time limit per job (`MAX_AUDIO_SECONDS` + 2400 s) |
| `whisperx_celery_queue_length` | Messages in the broker queue `transcription` |
| `whisperx_celery_unacked_messages` | Messages that a worker holds but has not yet acknowledged (running jobs or jobs just fetched) |
| `whisperx_jobs_stuck` | running jobs whose worker no longer holds the lease (see "Stuck jobs"). After a child process crashes, the value can rise for a few seconds until the redelivery takes over the job |
| `whisperx_http_request_duration_seconds{method,route,status}` | Histogram of the request duration until the response has been sent completely |

In the histogram, `route` is the route template (e.g. `/api/jobs/{job_id}`, never a job ID), or
`unmatched` if no route matches; `status` is the class (`2xx` … `5xx`). It counts in the API
process and starts at 0 after an API restart. Example, 95th percentile per route:
`histogram_quantile(0.95, sum by (le, route) (rate(whisperx_http_request_duration_seconds_bucket[5m])))`.

**Alerts.** An Alertmanager is not part of the stack. Prometheus itself shows fired alerts:

```bash
docker compose exec prometheus wget -qO- http://localhost:9090/api/v1/alerts
```

For notifications, run an Alertmanager and enter it in the commented-out `alerting` block in
`observability/prometheus.yml`. The rules have unit tests (`observability/alerts.test.yml`,
`promtool test rules`); CI checks the configuration and the rules with the pinned Prometheus image.

| Alert | Trigger | What to do |
|---|---|---|
| `SkriptorApiDown` (critical) | Scrape fails for 5 min | `docker compose ps api`, `make logs S=api`; `/api/readyz` shows whether Postgres or Redis is missing |
| `SkriptorApiErrors` | within 10 min at least 5 and more than 5% of requests with 5xx | `make logs S=api`; `whisperx_http_request_duration_seconds_count{status="5xx"}` shows the affected route |
| `SkriptorQueueStuck` | for 15 min jobs are waiting but none is running | Check the worker: `docker compose ps`, `make logs S=worker` (or `S=worker-gpu`). If it runs without errors, see `SkriptorBrokerMessageLost` |
| `SkriptorBrokerMessageLost` | for 15 min more waiting jobs than broker messages that can start them | Messages lost, e.g. after a Redis restore or a crash between creation and enqueueing. No worker will start these jobs any more, but they occupy the `MAX_ACTIVE_JOBS_PER_USER` quota. The owner cancels them and creates them again; otherwise the maintenance service sets them to "Failed" (`pending` after 1 h, `queued` after 7 days) |
| `SkriptorJobStuck` | for 5 min running jobs without a worker (`whisperx_jobs_stuck`) | Worker killed or job aborted at the hard time limit. `docker compose exec api python -m app.manage stuck-jobs` lists them, `--fail` sets them to "Failed" (see "Stuck jobs"); the owner then restarts them |
| `SkriptorJobNotCompleting` | oldest running job over the hard time limit + 10 min | The worker process was killed or the message was lost; the job will not finish any more. `app.manage stuck-jobs --fail` sets it to "Failed" immediately (see "Stuck jobs"); otherwise the maintenance service does so after the hard time limit plus 1 h; the owner then restarts it |

List unfinished jobs (read-only; default user and database `whisperx`):

```bash
docker compose exec -T postgres psql -U whisperx -d whisperx -c \
  "SELECT id, user_id, status, created_at, started_at FROM jobs
   WHERE status IN ('pending', 'queued', 'running') ORDER BY created_at"
```

## Logs

All services write to stdout/stderr; Docker rotates by size (`json-file`, 5 × 10 MB per service);
`make logs S=<dienst>` shows them.

- **api, worker and maintenance**: with `ENVIRONMENT=prod` one JSON line per event (`timestamp`,
  `level`, `event`; lines from libraries such as uvicorn, SQLAlchemy or Celery additionally with
  `logger`), in `dev` readable key-value lines. `LOG_LEVEL` applies to all of them; the
  `--loglevel` in the worker command no longer has any effect. uvicorn's two start lines before the
  app starts and Celery's start banner remain plain text. uvicorn's access log is off; the API
  writes one `http_request` line per request ("Data minimisation: logs, audit log, telemetry").
  httpx logs only warnings, otherwise every outgoing URL would be in the log (including the HIBP
  prefix of a password hash).
- **Caddy**: JSON lines for every request (`http.log.access`) and for errors while handling one
  (`http.log.error`, e.g. `502`). Query strings are shortened to `?REDACTED` (they carry OIDC
  `code`/`state`, presigned S3 signatures and upload keys), request and response headers are
  omitted (CSRF token, `Location` with the OIDC code), and client IPs appear in the log only as a
  network prefix: `/24` (IPv4) or `/48` (IPv6), configurable via
  `CADDY_LOG_IPV4_PREFIX`/`CADDY_LOG_IPV6_PREFIX` (`32`/`128` = full address). The full IP for
  sign-in analysis is in the audit log (until the IP-address period; with `AUDIT_TRUNCATE_IP` only
  the network). An outer proxy (subpath mode) logs according to its own configuration; set the same
  truncation there.

```bash
# Caddy: requests of the last hour that were not answered with 2xx/3xx
docker compose logs --no-log-prefix --since 1h caddy | grep '"logger":"http.log.access"' | grep -v '"status":[23]'
```

## Scaling

- **GPU-bound**: one worker process per GPU (`--concurrency=1`, the model stays warm). For more
  throughput, more GPUs + one worker each (`CUDA_VISIBLE_DEVICES`, its own `-n` name, optionally its own queue).
  A lease per job (`lease:<job_id>` in Redis) ensures that a redelivered job does not start a
  second time while another worker is still processing it.
- **API** is stateless (sessions in Redis) → horizontally scalable behind Caddy.

## Resource limits

Configurable via `.env` (cgroup limits). They take effect on `docker compose up -d`; the affected
containers are recreated in the process.

| Variable | Default | Service | Note |
|---|---|---|---|
| `API_MEM_LIMIT` | `512M` | api | |
| `API_PIDS_LIMIT` | `256` | api | counts processes **and** threads; `-1` = unlimited |
| `WORKER_MEM_LIMIT` | `8G` | worker (CPU) | models stay resident per size/alignment language |
| `WORKER_PIDS_LIMIT` | `1024` | worker, worker-gpu | Torch/OpenMP thread pools grow with the number of cores |
| `WORKER_GPU_MEM_LIMIT` | `0` (off) | worker-gpu | opt-in, see below |
| `MAINTENANCE_MEM_LIMIT` | `256M` | maintenance | PIDs fixed at 64 |

The long-running infrastructure services have fixed PID limits and no memory limit (section
"Container hardening").

If a worker hits its memory limit, the kernel OOM killer usually terminates the Celery child
process. Thanks to `acks_late`/`reject_on_worker_lost` the job is redelivered (it starts after up
to two minutes, once the lease of the crashed process has expired); after three aborts it counts
as failed: "Job wiederholt abgebrochen" ("job repeatedly aborted"). Choose generous limits for that
reason.

**Unified memory (DGX Spark / GB10):** The GPU shares the system DRAM. According to measurements in
the NVIDIA developer forum, GPU allocations (`cudaMalloc`) are **not** counted against the cgroup
limit. `WORKER_GPU_MEM_LIMIT` therefore limits only the CPU share (Python, audio buffers, loading
the models) and does **not** protect the host from exhausted GPU memory. That is why it is off by
default. Before setting it, measure on the target hardware while no job is running:

```bash
docker compose up -d --force-recreate worker-gpu   # fresh cgroup => memory.peak from start
C=$(docker compose ps -q worker-gpu)
docker compose exec worker-gpu cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/pids.max   # max / 1024
# Start a reference job (e.g. a 30-min MP3 with diarization) and record in parallel:
while sleep 2; do docker stats --no-stream --format '{{.MemUsage}} {{.PIDs}}' "$C"; \
  nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader; done | tee /tmp/wx-mem.log
# after the job:
docker compose exec worker-gpu cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events
```

`memory.peak` (bytes) is the CPU-side peak. It includes reclaimable page cache and therefore
tends to be too high. Recommendation: set `WORKER_GPU_MEM_LIMIT` ≥ 2 × `memory.peak`, then repeat the
same job as well as a short job in a second language. Expected: the same runtime, `oom_kill 0` in
`memory.events` and `docker inspect -f '{{.State.OOMKilled}}' "$C"` = `false`.
Reset with `WORKER_GPU_MEM_LIMIT=0`.

## Container hardening

All services run with `no-new-privileges` and `cap_drop: ALL` (anchor `x-hardened` in
`docker-compose.yml`). Images that start as root get back only the capabilities their entrypoint
needs. `backend/tests/test_compose_hardening.py` pins down the matrix.

| Service | Process | `cap_add` | Rootfs | tmpfs | PID limit |
|---|---|---|---|---|---|
| caddy | root | `NET_BIND_SERVICE` | read-only | `/tmp` | 512 |
| api | uid 10001 | – | read-only | `/tmp` | `API_PIDS_LIMIT` |
| migrate | uid 10001 | – | read-only | `/tmp` | – (one-off job) |
| maintenance | uid 10001 | – | read-only | `/tmp` | 64 |
| worker | uid 10001 | – | read-only | `/tmp` | `WORKER_PIDS_LIMIT` |
| worker-gpu | uid 10001 | – | read-only, can be switched off | `/tmp` | `WORKER_PIDS_LIMIT` |
| frontend | root | – | read-only | – | – (one-off job) |
| postgres, keycloak-db | root → `postgres` | `CHOWN DAC_OVERRIDE FOWNER SETGID SETUID` | read-only | `/var/run/postgresql` | 512 |
| redis | root → `redis` (uid 999) | `CHOWN DAC_OVERRIDE SETGID SETUID` | read-only | – | 128 |
| minio | root | – | read-only | `/tmp` | 1024 |
| minio-init | root | – | read-only | `/tmp` | – (one-off job) |
| keycloak | uid 1000 | – | writable | – | 1024 |
| prometheus | `nobody` | – | read-only | – | 512 |
| pg-backup | root | `DAC_OVERRIDE` | read-only | `/tmp`, `/var/tmp` | 128 |

- **Capabilities:** Those of Postgres and Redis are needed only by the entrypoint while it runs as
  root. It checks or takes ownership of the data directory (`find … -exec chown`; from the second
  start it is `0700`, hence `DAC_OVERRIDE`) and then switches user (`gosu` or `setpriv`). The
  servers themselves run without capabilities. `/usr/bin/caddy` carries the file capability
  `cap_net_bind_service`; without it even the start fails (`operation not permitted`).
  `pg-backup` keeps `DAC_OVERRIDE` so that `./backups` stays writable even if the directory belongs
  to the operator instead of root, and so that it can read the erasure journal (uid 10001, `0640`).
  `make restore-probe` additionally grants `CHOWN`, `SETUID` and `SETGID` only to the probe's
  one-off container (the throwaway PostgreSQL runs as user `postgres`; "Backups").
- **File permissions:** Without `DAC_OVERRIDE`, root reads only what it owns or what is
  world-readable. The secret files must therefore be `0644` as documented (section "Secrets"), and
  `redis/redis.conf` must be world-readable because Redis reads it as uid 999 (otherwise Redis
  aborts with `can't open config file … Permission denied`; `chmod 644 redis/redis.conf`, the
  default for `git clone` with umask `022`). With empty or unreadable credentials, MinIO does
  not start, rather than falling back to the well-known default credentials.
- **Limits:** PID limits count processes and threads. The fixed values are far above the measured
  idle level (Keycloak ≈ 55, MinIO ≈ 15, Caddy ≈ 13, Postgres ≈ 7 plus one process per
  connection); change them via `docker-compose.override.yml`. Only api, maintenance and the workers
  have memory limits: an OOM kill of Postgres, Redis, MinIO or Keycloak would weigh more heavily
  than the protection.
- **Keycloak** keeps a writable rootfs: in production mode (`start --optimized`) it no longer
  rebuilds the server at every start, but operation with a read-only rootfs has not been tested yet
  (it writes under `/opt/keycloak/data`).

**Updating an existing installation:** Check `stat -c '%a %n' secrets/* redis/redis.conf` first
(`644` everywhere). `docker compose up -d` recreates the changed services, on a GPU host also the
worker (drain it first, section "Updates and restarts without losing jobs"). Redis then runs
as uid 999; on its first start its entrypoint takes over, once, the files in `/data` that were
previously owned by root. Rollback path: restore the previous `docker-compose.yml` and run
`docker compose up -d`; Redis then runs as root again with default capabilities and keeps reading
its files.

**GPU worker read-only:** Only `/models` (HOME, TMPDIR, the HF, Torch and XDG caches,
`CUDA_CACHE_PATH`; Triton and Matplotlib put their caches under HOME by default) and `/tmp` are
writable. CI cannot check this (no GPU). Before the first update on the GPU host, therefore test
in a separate Compose project that touches neither the running containers nor their volumes:

```bash
nvidia-ctk --version    # 1.20.0 may not start read-only containers with CDI (fixed in 1.20.1)
docker compose -p skriptor-ro -f docker-compose.yml run --rm --no-deps worker-gpu python -c \
  "import torch, ctranslate2, whisperx, pyannote.audio; print(torch.cuda.is_available(), ctranslate2.get_cuda_device_count())"
docker compose -p skriptor-ro -f docker-compose.yml down -v
```

Expected: `True 1` and no `read-only file system` message. If the worker does not start read-only,
set `WORKER_GPU_READ_ONLY=false` in `.env` and run `docker compose up -d worker-gpu`; the rest of
the hardening stays active.

Check after the update:

```bash
docker compose ps                     # everything running/healthy, no restart loops
docker compose top redis postgres     # redis-server and postgres do not run as root
docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' $(docker compose ps -q worker-gpu)   # GPU host: true
docker compose logs --since 10m | grep -i -E 'operation not permitted|permission denied|read-only file system'
```

## Updates and restarts without losing jobs (Drain)

`docker compose up -d` (with a changed image or changed configuration), `stop`, `restart` and
`down` send `SIGTERM` to the affected containers and wait at most for their `stop_grace_period`.
After that comes `SIGKILL` (Docker default: 10 s).

| Service | Wait time | Behaviour on `SIGTERM` |
|---|---|---|
| `worker`, `worker-gpu` | `WORKER_STOP_GRACE_PERIOD` (default `30m`, format like `90s`, `1h`) | Celery performs a warm shutdown: it accepts no new job, finishes the running one and exits. Without a running job the worker exits immediately. While it waits, `up -d` starts none of the recreated containers, not even the API: **outage until the job ends, at most for the wait time (default 30 minutes)** (see below). |
| `api` | 75 s | uvicorn stops accepting new connections. Running requests (especially uploads in proxy mode) may continue for another 60 s (`UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN`). After that uvicorn aborts them, and before exiting the API deletes the half-written upload file (up to 10 s). From the stop until the new API starts, Caddy responds with `502`. |
| `maintenance` | 60 s | A running deletion run ends after the current entry and records itself in the run log; the next run after the start carries on. |

**Outage during updates without draining:** `docker compose up -d` first stops all containers it
recreates and starts the new ones only once the last old one has stopped. `api` and the worker are
built from the same backend sources, so a backend update (`make up`, `docker compose up -d --build`)
recreates both. If a job is running at that moment, the API stays down until the job ends, at most
`WORKER_STOP_GRACE_PERIOD`, and Caddy responds with `502` for that long. Every other service that
the same call recreates (such as Caddy with a new image, or services with changed resource limits)
stays down just as long.

If the worker container is ended by `SIGKILL` (job longer than the wait time, `docker kill`, host
crash), its job stays at "Running" until Redis redelivers it after the `visibility_timeout` (hard
time limit plus 1 h, by default about 7 h 40 min from delivery) and it starts over, or until the
maintenance service ends it as stuck (see "Stuck jobs"). Each such abort uses up one of the three
delivery attempts; after the third the job fails with "Job wiederholt abgebrochen" ("job repeatedly
aborted"). After an update
without draining, therefore check `docker compose exec api python -m app.manage stuck-jobs`.

Therefore **drain the worker before every update that recreates it** (steps 1 and 2 before
`up -d`). Meanwhile the API stays reachable, and new jobs wait in the queue. The empty worker then
stops immediately, and the API is unavailable only while the containers are switched over. Also drain:

- before restarting the host: on shutdown Docker stops all containers at the same time and ignores
  `depends_on`. Postgres, Redis and MinIO therefore end while the job is still running, and the job
  fails despite the wait time. In addition, systemd ends the Docker service after its own stop
  timeout (often 90 s).
- at the first update from version 0.2.0 or older: an existing container keeps the wait time it was
  created with, which for those versions is 10 s.

```bash
W=worker-gpu                                   # CPU profile: W=worker
# Function instead of variable so that it works the same in bash and zsh (macOS):
cel() { docker compose exec "$W" celery -A app.transcription.celery_app.celery_app "$@"; }
# 1. Stop accepting new jobs (applies to all workers on the broker). New jobs stay in the queue:
cel control cancel_consumer transcription
# 2. Repeat until no job is running (output "- empty -"). The API stays reachable meanwhile:
cel inspect active
# 3. Update or restart as usual; a recreated worker reads the queue again at start:
docker compose up -d --build
# 4. Check that the worker reads the queue "transcription" again:
cel inspect active_queues
#    If it is missing (the worker was not recreated in step 3), add it again:
cel control add_consumer transcription
```

Do not update the API beforehand with `docker compose up -d --build api` to avoid the outage:
through the `migrate` dependency, new migrations would run while the old worker is still computing.

Uploads in proxy mode (`STORAGE_PROXY_MODE=true`) go through the API. A running upload delays the
stop of the old API by up to 60 s and is aborted after that. Before step 3,
`docker compose exec api find /var/cache/wx -type f -ls` shows whether one is running (empty output: none).
Even a file that no longer changes can belong to a running upload: the API is transferring it to
MinIO, or the client is stalling. Leftovers of API processes that were killed earlier (`SIGKILL`,
crash) can be recognised by a timestamp far in the past. The API deletes them at its next
start once they are older than 6 h ("Temporary files" under "Data minimisation: logs,
audit log, telemetry"); before that they can be deleted with
`docker compose exec api rm /var/cache/wx/<datei>` (they contain uploaded audio).

To abort immediately on purpose, for example in development: `docker compose down -t 5` or
`stop -t 5`, or `WORKER_STOP_GRACE_PERIOD=30s` in `.env`. More time for API uploads: in a
`docker-compose.override.yml`, raise `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN` (seconds) and
`stop_grace_period` together for the `api` service, with `stop_grace_period` at least 15 s larger.

## Health / operations

```bash
curl -k https://<app>/api/healthz    # Liveness
curl -k https://<app>/api/readyz     # Readiness (Postgres + Redis + MinIO)
docker compose ps                    # health status of the containers
make logs S=worker                   # worker logs (pipeline events)
```

`/api/readyz` responds with `503` (`"status": "degraded"`) as soon as one of the services is
missing, and in `checks` names per service only `ok` or the error type. For MinIO the API checks
reachability, credentials and both buckets with one signed `HEAD` per bucket (`BucketMissing`:
`minio-init` has not created them; the app's service user is not allowed to create buckets, so run
`docker compose run --rm minio-init`). Connection setup and response have 2 s each, without retry;
at most two such checks run at the same time.

Container health checks (`docker compose ps`, `docker inspect`):

| Service | Check |
|---|---|
| `api` | `/api/healthz` (liveness, without dependencies) |
| `caddy` | Site `:8099` only on the container's loopback; not published, not reachable from other containers. If you mount your own file via `CADDYFILE`, include this block in it, otherwise `caddy` stays `unhealthy` |
| `minio` | `/minio/health/live` |
| `worker`, `worker-gpu` | Age of `/tmp/worker-heartbeat`: the worker renews the file every 15 s as long as it is connected to the broker and its main loop is running (also during a job that runs in the child process). Older than 90 s ⇒ `unhealthy`, e.g. during a Redis outage; `healthy` again after reconnecting. If a worker is still finishing its job while stopping (warm shutdown, "Drain"), it no longer renews the file and can become `unhealthy`, without consequences |
| `maintenance` | `python -m app.maintenance --healthcheck`: age of a heartbeat file in `/tmp` that the service renews at every poll and during a run ("Maintenance service & deletion runs") |
| `postgres`, `keycloak-db` | `pg_isready` |
| `redis` | `PING` |
| `keycloak` | `/health/ready` |

The health checks only show the status: Docker does **not** restart an `unhealthy` container;
monitoring must poll the status. Only `caddy` (for `api`) and the services that depend on Postgres,
Redis and the Keycloak DB wait for `service_healthy`; `minio-init` still waits with its own loop.

**Stuck jobs:** A job's broker message stays unacknowledged until the job ends (`acks_late`).
Redis redelivers it only after the `visibility_timeout`; that is one hour above the hard time limit
(`MAX_AUDIO_SECONDS` + 40 min), so about 7 h 40 min with the default. This way a job that is still
running never enters the queue a second time. But if a worker is killed (`SIGKILL`, power failure)
or a job exceeds the hard time limit (Celery then acknowledges the message and ends the process),
the job stays at "Running" until the broker redelivers it or the maintenance service ends it after
the hard time limit plus 1 h (see "Maintenance service & deletion runs"). Until then it counts
against the user's quota and cannot be cancelled. Skriptor recognises such jobs faster by the
missing lease: the worker renews it every 30 s, so at the latest 2 min after the worker fails, the
job counts as stuck.

```bash
docker compose exec api python -m app.manage stuck-jobs          # list; exit code 1 if there are any
docker compose exec api python -m app.manage stuck-jobs --fail   # mark as failed
```

`--fail` immediately sets the status to "Failed" with a note that the worker was no longer
reachable; the user then restarts the job. If the broker does deliver the old message later after
all, the worker skips it. Without Prometheus, the call without `--fail` is also suitable as a cron
check. Update the API and the worker in the same step: a worker without a lease (older version)
would make every running job appear stuck; in that case, do not use `--fail`.
Before restarting or rebuilding the worker, wait for running jobs to finish: "Updates and restarts
without losing jobs (Drain)" or [Draining the worker](RUNBOOKS.md#draining-the-worker).

Migrations run automatically at start (`migrate` service). Manually: `make migrate`.
Before a rollback to an older release, downgrade the database to that release's revision with the
**new** image, and only then start the old image, e.g. back to 0.3.0:
`docker compose run --rm migrate alembic downgrade 0007` (revision `0008` drops the links set in
the admin area; 0.3.0 links what `PRIVACY_URL` and `IMPRINT_URL` say), back to 0.2.0:
`docker compose run --rm migrate alembic downgrade 0001`. In the process, revision `0002`
re-encrypts the TOTP secrets back to the old key; without this step the old image's `migrate`
does not start (unknown revision). The full procedure is under "Updates & rollback".

**Lost authenticator** (local account with 2FA): `make reset-totp EMAIL=…` (or
`docker compose exec api python -m app.manage reset-totp --email …`) disables the account's 2FA
and writes the audit entry `totp_disabled` (`via: cli`). The user then signs in with the password
only and sets up 2FA again in their account. If the account is locked after failed attempts, also
run `make unlock EMAIL=…`. Existing sessions remain valid; if misuse is suspected, deactivate the
account in the admin area (ends all sessions) and activate it again.
