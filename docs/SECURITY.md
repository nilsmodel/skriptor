**English** · [Deutsch](de/SECURITY.md) · [Français](fr/SECURITY.md)

# Security concept

Security concept for **Skriptor** (state of the art, 2026). This overview maps the controls to the
implementation; limits are listed under "Known limitations".

## Authentication & sessions (BFF pattern)

- **Opaque server sessions** in Redis; as proof of session the browser holds only a random session
  ID (256 bits) in `__Host-sid` (`HttpOnly`, `Secure`, `SameSite=Lax`, `Path=/`, no `Domain`),
  plus the CSRF cookie and, during SSO login, a state cookie. In subpath mode (`BASE_PATH`),
  `__Host-` is not possible: there `wx_sid`, `wx_csrf`, `wx_oidc_state` with `Path=<BASE_PATH>`.
  Idle timeout 8 h (sliding), absolute 24 h. OIDC access and refresh tokens are kept
  **exclusively server-side**; the ID token reaches the browser only at logout (as `id_token_hint`
  in the IdP's logout URL). → `app/security/sessions.py`, `app/config.py`
- **Argon2id** (m=64 MiB, t=3, p=1) via `pwdlib`, transparent rehashing at sign-in (only after all
  checks, so that a later rejection does not cost a second hash run).
  In requests (sign-in, password change, disabling 2FA), Argon2 runs in worker threads, at most 2
  at a time: meanwhile the event loop serves other requests, and hashing uses at most 128 MiB, far
  below the API's memory limit (`API_MEM_LIMIT`).
  → `app/security/passwords.py`
- **Keycloak OIDC**: Authorization Code flow + **PKCE (S256)**, confidential client; `state`
  (single-use, 10 min, bound to the browser by an HttpOnly cookie), `nonce`, `return_to` only as a
  relative path. ID token validation (JWKS signature, RS256 only, `iss`/`aud`/`exp`/`iat`/`nonce`).
  Front-/back-channel separation (browser → public issuer, backend → internal URL).
  Server-side token refresh shortly before the access token expires; if it fails (Keycloak session
  ended, user locked), the app session ends. RP-initiated logout. An account deactivated in the app
  is already rejected by the callback: no session, no adoption of role or e-mail, audit
  `login_failure`, return to the sign-in page with a notice (`/login?error=disabled`).
  → `app/auth/oidc.py`, `app/auth/oidc_routes.py`, `app/auth/provisioning.py`, `app/auth/deps.py`
- **Account takeover protection**: OIDC identity via `(iss, sub)` (unique in the DB), **never by
  e-mail alone**; no auto-linking: if the e-mail of a new SSO account collides with an existing
  account, the sign-in is rejected. E-mail addresses only with `email_verified` (otherwise the
  placeholder `<sub>@sso.local`). The field `email_verified` describes the stored address: it is
  set only as long as that address is the one the IdP currently reports as verified. The
  placeholder never counts as verified, and neither does an old address that remains because the
  new verified one already belongs to another account (log `oidc_email_not_synced`). SSO accounts
  cannot sign in with a password; `create-admin` rejects them. → `app/auth/provisioning.py`,
  `app/auth/routes.py`, `app/manage.py`
- **Session rotation**: a new session ID at every sign-in; an older session that the browser sends
  along is discarded server-side by the app (local and SSO). **Invalidation of all sessions** on a
  password change, on a role change or deactivation by an admin, and when a user is deleted.
  → `sessions.py`, `app/auth/routes.py`, `admin/routes.py`, `app/privacy/erasure.py`
- **First-run admin** without a hard-coded password; password change enforced at first sign-in;
  bootstrap deactivates itself as soon as a user exists. → `app/auth/bootstrap.py`
- **TOTP 2FA** (optional) for local accounts (SSO accounts: 2FA in the IdP). Enabling (confirming
  the setup) and disabling only with password + valid code. Each code is valid only once, whether
  it was used at sign-in, for enabling, for disabling or for deleting the account (last consumed
  time step per user in Redis, checked and set atomically). Failed attempts at sign-in, enabling,
  disabling and account deletion count towards the account lockout. Secret encrypted at rest
  (Fernet) with a dedicated HKDF subkey of `app_secret_key`, separate from the CSRF key. Secrets
  stored before the key separation (key derived via SHA-256 from `app_secret_key`) remain
  readable; migration `0002` re-encrypts them, its downgrade converts them back. Authenticator
  lost: `python -m app.manage reset-totp --email …` (or `make reset-totp …`) disables the local
  account's 2FA, with an audit entry.
  → `app/security/totp.py`, `app/security/keys.py`, `app/auth/routes.py`, `app/manage.py`

## Authorisation

- **Default deny, least privilege.** Every protected route declares its guard (`active_user`,
  `require_admin`; `active_user` also blocks while a password change is pending). The app reads
  role (`user`/`admin`) and status from the user record on every request, never from request
  data. → `app/auth/deps.py`
- **SSO roles**: at every OIDC login the app takes the role from the access token (signature,
  `iss`, `exp` checked); for `OIDC_ADMIN_ROLES` only realm roles and roles of the app's own client
  count. The admin API rejects role changes to SSO accounts with `409`; deactivation remains
  possible. → `app/auth/oidc.py`, `app/auth/provisioning.py`, `app/admin/routes.py`
- **Required role for SSO** (optional, `OIDC_REQUIRED_ROLES`): without one of the roles (or an
  admin role; counted as for `OIDC_ADMIN_ROLES`), the callback rejects the sign-in
  (`/login?error=role`) before an account is created or synchronised and before a session exists.
  The check is repeated at every renewal of the access token; if the role is missing then, the
  session ends.
  → `app/auth/oidc.py`, `app/auth/oidc_routes.py`
- **Pilot mode** (optional, runtime switch): new SSO accounts without an admin role start as
  `pending`. For them, the guard `approved_user` (part of `active_user` and thus of
  `require_admin`) answers every call made with a session with `403 pending_approval`; only
  `/auth/me`, `/auth/csrf` and `/auth/logout` do not use it, and a test keeps this list closed
  (`tests/test_pilot_mode.py`). Approval and rejection (= deactivation, sessions end) only by
  admins or the CLI, each with an audit entry in the same transaction; an account pending deletion
  cannot be readmitted this way. → `app/auth/approval.py`, `app/auth/deps.py`,
  `app/admin/routes.py`, `app/manage.py`
- **Tenant isolation**: every job query is filtered by `user_id` (other users' jobs: `404`).
  Admins can read, download, cancel and delete any job; the API lists all jobs only with
  `scope=all`. Jobs only from object keys in the schema of `POST /uploads` under the user's own
  user ID; downloads only after an ownership check. The separation lies solely in the application
  (no Postgres row-level security). → `app/jobs/repository.py`, `app/jobs/routes.py`
- **Admin protection rules**: the last active admin (SSO admins count too) cannot be demoted,
  deactivated or deleted, not even via the account page; in the user management, self-deletion is
  blocked (you delete your own account on the account page). Emergency access:
  `python -m app.manage create-admin` (in SSO-only operation, set `LOCAL_LOGIN_ENABLED=true` first).
  → `app/admin/routes.py`, `app/manage.py`
- **SSO-only operation** (optional, `LOCAL_LOGIN_ENABLED=false`): the API rejects `POST /auth/login`
  with `403` without checking the password, ends open password sessions at the next request, and
  `GET /auth/config` reports `local_login_enabled: false`, so that the sign-in page offers only SSO.
  Without `OIDC_ENABLED=true`, local sign-in stays on (so nobody is locked out). The bootstrap admin
  and `create-admin` still create local accounts; these can sign in only once local sign-in is
  switched back on. → `app/config.py`, `app/auth/routes.py`, `app/auth/deps.py`

## CSRF / CORS / headers

- **Signed double-submit CSRF token** (`__Host-csrftoken`, subpath `wx_csrf`; HMAC-SHA256 with a
  dedicated HKDF subkey of `app_secret_key` over the session ID and a per-session secret; header
  `X-CSRF-Token`, constant-time comparison) + Origin allowlist (origin from `APP_PUBLIC_URL`;
  without an `Origin` header the token decides) on all mutating requests of a session.
  The only exception is `POST /auth/login` (no session yet). The session stores the key version of
  its token: sessions from a release before the key separation keep their token until expiry (at
  most 24 h); new sessions accept only tokens under the subkey.
  → `app/security/csrf.py`, `app/security/keys.py`, `deps.require_csrf`
- **CORS** pinned exactly to the app origin, `allow_credentials=True` (never `*` + credentials).
- **Security headers** at the edge (Caddy): HSTS (default `max-age=31536000`, this host only;
  `includeSubDomains`/`preload` only via `HSTS_VALUE`), CSP (`default-src 'self'`,
  `frame-ancestors 'none'`, `object-src 'none'`, …), `X-Content-Type-Options`, `X-Frame-Options`,
  `Referrer-Policy`, `Permissions-Policy`; `Server` and `Via` removed. In multihost mode only for
  the app site, not for the Keycloak site or the S3 site. The app additionally sets
  `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy` and, on `/api/` responses,
  `Cache-Control: no-store`. → `caddy/Caddyfile`, `caddy/Caddyfile.subpath`,
  `app/security/headers.py`
- **Operator links** (privacy notice and legal notice; sign-in page, waiting page, footer): set by
  admins in the admin area, initially from `PRIVACY_URL` and `IMPRINT_URL`. Only absolute
  `http(s)` URLs with a host, or paths on this host (`/…`, not `//…`), without whitespace,
  control characters or backslashes, at most 2048 characters. The admin API checks this when a link
  is saved (`422` for `javascript:`, `data:` …; the column holds no more than 2048 characters), and
  with such a value in `.env` the configuration fails at startup. Every change is audited
  (`legal_links_changed`, old and new link); `LEGAL_LINKS_LOCKED=true` refuses changes (`409`) and
  serves the `.env` values. `/api/branding` serves the stored links without sign-in (they are
  public anyway) and falls back to the `.env` values when the database cannot be read. The SPA
  checks the same form again before rendering and opens the links with `rel="noopener noreferrer"`.
  → `app/config.py`, `app/admin/settings_routes.py`, `app/runtime_settings.py`,
  `frontend/src/components/LegalLinks.tsx`

## Brute force / password policy

- **Per-IP rate limit** on login (default 10/min, 100/h; only failed attempts count — an attempt
  with a proven password is refunded so that users behind a shared NAT/proxy do not lock each other
  out) + **per-account lockout** (10 failed attempts including wrong 2FA codes lock the e-mail
  address until 15 min after the first, also for unknown addresses; Redis counter under the
  address's pseudonymous reference (`lockout:<email_ref>`, HMAC), not under the address itself,
  INCR+EXPIRE NX atomically via MULTI/EXEC, requires Redis ≥ 7.0); a per-IP limit also on the OIDC
  login start (`OIDC_LOGIN_RATE_PER_MINUTE`, default 60, 0 = off). The same limits apply to password
  and code checks within a session (password change, 2FA on/off): they consume the per-IP budget
  (refund after a proven password or code), every failed attempt counts towards the account lockout,
  and a locked account receives `429`. A success within the session does not reset the counter (only
  a complete sign-in does that). To unlock: `python -m app.manage unlock --email … | --ip … | --all`
  (or `make unlock …`). Generic error messages + timing equalisation against user enumeration; a
  deactivated account answers even a correct password as it would a wrong one (the reason appears
  only in the audit log). → `app/security/ratelimit.py`, `app/auth/routes.py`, `app/manage.py`
- Policy: 12–128 characters, no composition rules/rotation (NIST 800-63B); optional
  **HIBP k-anonymity screening** (`HIBP_CHECK_ENABLED`); checked at every password change (initial
  passwords from bootstrap/`create-admin` must be changed at first sign-in).
  → `app/security/passwords.py`, `hibp.py`

## Uploads / data

- **Uploads**: in multihost mode via presigned PUT directly to MinIO (the API does not buffer large
  bodies). In storage proxy mode (`STORAGE_PROXY_MODE=true`, required in subpath mode), the API
  counts the bytes against `MAX_UPLOAD_BYTES` (otherwise `413`), stores the body on the disk volume
  `apicache` and uploads it to MinIO; `PUT /api/uploads/blob` only for keys that `POST /uploads`
  issued to this user, and only once (afterwards `403`). Hard size caps at the edge (Caddy)
  **and** a server-side HEAD recheck before enqueueing, plus a byte cap when the worker downloads;
  strict format and ownership check of the object key; an upload belongs to exactly one job (a
  second `POST /jobs` with the same key: `409`). Upload URLs are valid for 1 h.
  → `app/jobs/routes.py`, `app/jobs/repository.py`, `app/storage/minio_client.py`
- **Source recording deleted after completion**: if retention is active (mode `on`) and
  "Delete once the job has finished" is set, the worker deletes the recording as soon as the job
  ends (completed, failed, cancelled); the deletion run catches up on failures. Copies that a
  hard-killed process left in the temp directories of the API and the worker are removed at the
  next start. → `app/transcription/tasks.py`, `app/privacy/retention.py`, `app/tempfiles.py`
- Job error texts in the UI are fixed German messages; exception details appear only in the worker
  log. → `app/transcription/tasks.py`
- Validation errors (`422`) give only `type`, `loc` and `msg` for each error; `input` (the
  submitted value, or the whole JSON body if a field is missing) and `ctx` from FastAPI's default
  response are omitted. Lone surrogates in JSON strings (`"\ud800"`) result in `422` instead of
  HTTP 500. → `app/errors.py`
- **Server-side validation** via `ffprobe` (audio track present, duration cap) — the extension/MIME
  type is never trusted. In addition, decoding is limited (`ffmpeg -t`, `-fs`, timeout), because
  metadata can be missing or lie; files without a determinable duration (e.g. WebM from browser
  recordings) are capped only there. → `app/transcription/validate.py`, `pipeline.py`
- Downloads only after an ownership check (presigned GET 15 min; in proxy mode the API streams).
  Presigned GETs carry `Cache-Control: no-store` so that deleted transcripts do not remain in the
  browser cache. If retention has deleted the results or the object is missing from storage,
  download and stream answer with `410 Gone`.
- **Retention** is implemented by the service `maintenance` (runs hourly by default, Postgres
  advisory lock, objects before database records, never data of unfinished jobs): time-based
  deletions only in mode `on`, after an update only after activation by an admin, even with
  `RETENTION_LOCKED=true`. In every mode it ends stuck jobs, completes pending account deletions
  and removes objects that no job needs any more (older than 24 h). The app manages the buckets'
  lifecycle rules as a safety net (uploads at least as long as a job can stay unfinished;
  transcripts period + 7 days), none outside `on`. The run log and the audit event
  `retention_run` contain only counts. Before retention is switched on or a period is shortened,
  the admin area shows what the next run would delete; the preview and "Run now"
  (`retention_run_requested`) delete nothing themselves. The preview names the accounts affected
  by inactivity only in the response to the admin, never in the log.
  → `app/privacy/retention.py`, `app/maintenance.py`, `app/admin/retention_routes.py`,
  docs/OPERATIONS.md
- **Deletion without leftovers**: when a job is deleted, the API first removes its objects (upload
  folder and transcripts; the source file remains as long as another job of the same user uses
  it) and only then the row; if storage is unreachable, the job stays (`503`). If a worker still
  uploads transcripts after the deletion, it removes them again. The storage deletion functions
  retry transient errors and report persistent ones instead of swallowing them; they never delete
  a whole bucket or area, only `<bereich>/<id>/…`.
  → `app/storage/minio_client.py`, `app/privacy/erasure.py`, `app/transcription/tasks.py`
- **Erasure journal against restores**: every deletion of an account (phase 2) or a job (API,
  retention periods) writes the UUID to `erasure_journal` in the same transaction (never an e-mail
  address or file name, never best-effort). The maintenance service mirrors new entries every 30 s
  into a file on a dedicated volume `erasurejournal` (outside `pgdata`, file permissions `0640`);
  the backup service copies it next to the sets after every dump of the app database and every 5 min
  between runs (volume mounted read-only). After a restore, `erasure-journal replay` deletes every
  account or job in the journal that exists again (audit `erasure_replayed`); this does not happen
  automatically. Entries expire after the backup window plus 7 days (`ERASURE_JOURNAL_DAYS`).
  → `app/privacy/journal.py`, OPERATIONS.md "Backups"
- **Deleting an account** (admin, `DELETE /api/admin/users/{id}`) in two phases: phase 1 locks the
  account (`disabled`, `deletion_requested_at`; no sign-in, cannot be reactivated), cancels waiting
  jobs, sets the cancel flag on running ones and ends all sessions. Phase 2 runs only once no job of
  the account is running any more (a job that has been "Running" for longer than the hard task time
  limit plus 1 h has no worker any more and does not hold things up): end the sessions again, delete
  both object prefixes of the account, then, in one transaction, pseudonymise the audit entries (IP,
  user agent, request ID and e-mail or e-mail reference removed; also entries without an actor that
  carry a former address of the account), delete the account together with its jobs and write
  `user_deleted`; finally, delete the lockout, hourly and TOTP counters in Redis. Both phases run
  regardless of the retention mode. The last active admin cannot be deleted (not even by two admins
  deleting each other at the same time). → `app/privacy/erasure.py`, `app/admin/routes.py`
- **Deleting your own account** (account page, `DELETE /api/account`, session + CSRF): final and
  without a waiting period, via the same two phases (`deletion_requested_by: self`). Requires the
  e-mail address as confirmation and re-authentication: for local accounts the password and, with
  2FA active, a (single-use) code, subject to the login limits (per-IP budget, account lockout,
  `reauth_failure`); for SSO accounts a sign-in at the IdP no more than 15 minutes ago. What counts
  is the ID token's `auth_time` (when the person signed in at the IdP), not the age of the app
  session; the SPA obtains a new sign-in with `/api/auth/oidc/login?reauth=1` (`prompt=login`,
  `max_age=0`). An IdP that ignores this and silently reuses its session delivers the old
  `auth_time`; the deletion then remains rejected (`403`, `X-Reason: reauth-required`). The last
  active admin gets `409`. Afterwards all sessions end, the cookies are deleted, and SSO sessions
  receive the IdP's logout URL. Deactivated accounts and accounts pending deletion cannot sign in;
  for them, an admin exports or deletes.
  → `app/privacy/account_routes.py`, `app/auth/reauth.py`, `app/auth/oidc.py`
- **Data export** (Art. 15/20; account page, for admins per account in the user management): ZIP
  with account data, jobs, transcripts still stored and the audit entries the account triggered,
  plus the admin actions on the account without the admin's identity. Never included: password
  hash, TOTP secret, source recordings, data of other accounts. For failed sign-ins and lockouts,
  IP address and user agent are left out (`network_data_withheld`), because they may come from
  third parties who entered the e-mail address. Two steps, so that a link from elsewhere does not
  trigger an export (the session cookie travels along with `SameSite=Lax`): `POST` (session +
  CSRF) counts towards the hourly limit (5 per account, 30 per admin) and issues a random,
  single-use token for 60 s (Redis stores only its SHA-256); `GET` with this token and the same
  sign-in delivers the archive (`Cache-Control: no-store`). The archive is built while it is sent
  (no temp file, at most one transcript in memory; transcripts over 256 MiB are only listed).
  Audit `data_exported` with counts (admin: with `target`).
  → `app/privacy/export.py`, `app/privacy/account_routes.py`, `app/admin/routes.py`
- **Per-user quotas** (admins exempt): maximum number of unfinished jobs
  (`MAX_ACTIVE_JOBS_PER_USER`, already checked at `POST /uploads`), hourly windows for uploads/jobs
  (`UPLOAD_RATE_PER_HOUR`, `JOB_RATE_PER_HOUR`), `batch_size` cap (`USER_MAX_BATCH_SIZE`).
  → `app/jobs/routes.py`, `app/security/ratelimit.py`

## Job reliability

- `task_acks_late` + `reject_on_worker_lost`, cooperative cancel flag (Redis), soft/hard timeouts,
  idempotency key, **no auto-retry on CUDA OOM**, VRAM cleanup between jobs.
  → `app/transcription/celery_app.py`, `tasks.py`
- `visibility_timeout` above the hard time limit, a lease per job with heartbeat: a redelivered
  job does not start twice as long as a live worker is processing it; running jobs without a
  worker show up after at most 2 min in `whisperx_jobs_stuck` and `app.manage stuck-jobs`
  (`--fail` sets them to "Failed" immediately). → `app/transcription/lease.py`
- Stuck jobs (never enqueued, broker message lost, worker crashed) are set to "Failed" by the
  maintenance service: `pending` after 1 h, `queued` after 7 days, `running` after the hard time
  limit plus 1 h. After that they no longer count against the job quota and do not hold up any
  account deletion. → `app/privacy/retention.py`

## Infrastructure

- **Network segmentation**: `data` (`internal: true`, no internet) carries Postgres, Redis, MinIO,
  Keycloak, Prometheus and the maintenance service (`maintenance`, only in this network). `public`
  is a normal bridge network with outbound access for Caddy, the API and the workers (ACME, model
  downloads, IdP, HIBP, SMTP, the optional update check). Only Caddy publishes host ports
  (`CADDY_HTTP_PORT`/`CADDY_HTTPS_PORT`, default 80/443, on all interfaces without
  `CADDY_BIND_ADDRESS`); behind an outer proxy, set `CADDY_BIND_ADDRESS=127.0.0.1` (Docker ports
  bypass the host firewall). Also reachable via Caddy are the bundled Keycloak in both modes
  (multihost: its own site, subpath: `/<BASE_SEG>/auth`) and, in multihost mode only, the S3 API.
  There is no egress allowlist. → `docker-compose.yml`, `caddy/`
- **ML library telemetry off**: pyannote.audio 4.0.7 sends usage metrics to
  `otel.pyannote.ai` by default; both workers set `PYANNOTE_METRICS_ENABLED=false`,
  `OTEL_SDK_DISABLED=true`, `HF_HUB_DISABLE_TELEMETRY=1` and `DO_NOT_TRACK=1` (in Compose and as a
  default in the code). → `app/transcription/__init__.py`
- **Version for admins only**: `GET /api/admin/system` (`require_admin`) reports the version and
  the build (`backend/app/REVISION`, written by `git archive`); `/api/branding` and the footer name
  neither, and `/api/docs` and `/api/openapi.json`, which carry the version, are off in prod. The
  app itself thus does not tell anonymous visitors which version runs.
  → `app/admin/system_routes.py`, `app/version.py`
- **Update check** (optional, `UPDATE_CHECK=true`, default off): only when an admin opens the admin
  area, at most once a day (an hour after a failure, one lookup at a time), the API asks
  `api.github.com` for the tags of `UPDATE_CHECK_REPO` (validated as `owner/name` at startup):
  HTTPS, 5 s timeout, no redirects, no credentials or cookies, a generic User-Agent, the answer cut
  off at 1 MiB. Only plain release tags (`v1.2.3`) are used, and every link shown is built from the
  repository and such a tag, never taken from the answer; a failure shows "Check failed" and logs
  no part of the answer. → `app/admin/update_check.py`, `app/config.py`
- **Edge (Caddy)**: `admin off`; body limits 10 MB for `/api/*`, `MAX_UPLOAD_SIZE` for the S3 site
  or `/api/uploads/blob`; body idle timeouts 5 min (multi-GB uploads); in subpath mode request
  headers up to 64 KiB (shared host). `/api/metrics` → `404`; the API does not check
  authentication there, Prometheus scrapes it on the internal network. Logs (access log and handler
  errors) as JSON without query strings (OIDC `code`/`state`, presigned signatures, upload keys)
  and without request and response headers, client IPs truncated to `/24` or `/48`;
  `scripts/test-caddy-log-redaction.sh` checks this in CI.
  On the S3 site (multihost), `/minio/*` (MinIO's admin, health and metrics API) → `403`, also in
  upper-case, percent-encoded and dot-segment spellings; likewise `403` for unsigned-trailer
  uploads (`X-Amz-Content-Sha256: STREAMING-UNSIGNED-PAYLOAD-TRAILER`, as a header or in the query)
  and S3 Select (`?select`, `?select-type`), and Caddy strips MinIO's own `X-Minio-*` headers
  from requests before forwarding them (countermeasures for open MinIO advisories, see "Known
  limitations"); `scripts/test-s3-minio-block.sh` checks this in CI.
- **Object storage with least privilege**: api, migrate, maintenance and the workers use a
  bucket-bound MinIO service user (policy `skriptor-app`: read, write and delete objects in
  `uploads`/`transcripts`, read, set and remove their lifecycle; no admin API, no other buckets,
  no creating or deleting buckets, no bucket policies). Only `minio` and `minio-init` mount the
  root credentials; presigned URLs carry the service user's access key ID. `minio-init` only
  creates buckets, the service user and the policy (no lifecycle rules), aborts on any error (api,
  maintenance and the workers then do not start), does not re-enable a service user that the
  operator has disabled, and refuses one that has more than `skriptor-app` (additional policies,
  groups). `mc` receives the root credentials and app keys via stdin, not on the command line.
  → `docker-compose.yml` (`minio-init`), `backend/tests/test_minio_service_user.py`
- **Bundled Keycloak** (profile `keycloak`): admin console/API and master realm → `403` except for
  `KC_ADMIN_ALLOW` (default `private_ranges`), paths with `;` → `400` (otherwise a bypass via path
  parameters); `scripts/test-kc-admin-block.sh` checks this in CI. Like the per-IP login limits,
  the block needs the real client IP at Caddy. If clients appear with a private gateway address
  (outer proxy without a matching `TRUSTED_PROXIES`, Docker's userland proxy, e.g. with IPv6 or
  under Docker Desktop), the default `private_ranges` lets all of them through; then set
  `KC_ADMIN_ALLOW` to the specific admin networks. The realm does not allow self-registration and
  enables brute-force protection (temporary lockout after 10 failed attempts, 1 to 15 min); for
  `master` and realms already imported, via `kcadm.sh` (OPERATIONS.md, "Hardening the bundled
  Keycloak"). By scope mapping, the client `skriptor` gets only the realm roles `skriptor-admin`
  and `skriptor-user` in the access token (*Full Scope Allowed* off, deprecated as of
  Keycloak 26.8); the same section converts realms already imported.
- **SMTP TLS** (optional notifications: completion e-mails from the worker, approval e-mails from
  the API): STARTTLS and implicit TLS with `ssl.create_default_context()`, i.e. the certificate
  chain against the image's system CAs, the host name against `SMTP_HOST`, TLS 1.2 or later.
  smtplib's own default checks neither the one nor the other. If the server does not offer
  STARTTLS, sending is aborted; credentials go only over the verified connection.
  → `app/notifications.py`, OPERATIONS.md ("E-mail notifications")
- **Container hardening**: all services `no-new-privileges`, `cap_drop: ALL` and log rotation;
  images that start as root get back only the capabilities of their entrypoint (Caddy
  `NET_BIND_SERVICE`, Postgres/Keycloak DB/Redis for the data directory and the user switch,
  `pg-backup` `DAC_OVERRIDE`; matrix: OPERATIONS.md, "Container hardening"). App containers (api,
  migrate, maintenance, workers) non-root (uid 10001); Redis, Postgres and the Keycloak DB switch
  to their service user after start. `read_only` root filesystem for all services except Keycloak
  (can be switched off for the GPU worker via `WORKER_GPU_READ_ONLY`), `/tmp` or the Postgres
  socket directory as tmpfs; api, maintenance and workers `init: true`. Health checks: Postgres,
  Keycloak DB, Redis, Keycloak, API (liveness), maintenance (heartbeat), MinIO, worker (heartbeat
  file) and Caddy (its own site `:8099`, only on the container's loopback, the admin API stays off;
  OPERATIONS.md, "Health / operations"). Resource limits for api, maintenance and workers via
  `.env` (GPU memory opt-in), fixed PID limits for the other long-running services
  (OPERATIONS.md, "Resource limits").
- **Docker secrets** (`/run/secrets`, `*_FILE`) for app keys and all credentials of Postgres,
  Redis, MinIO, OIDC and Keycloak; nothing sensitive in images. `HF_TOKEN` and `SMTP_PASSWORD`
  either as a secret file (`secrets/hf_token`, `secrets/smtp_password`) or from `.env` (see
  residual risks); the token reaches only the workers, the SMTP password the workers and the API.
  Redis with `requirepass` + `protected-mode` + destructive commands disabled; its health check
  passes the password via `REDISCLI_AUTH` instead of `-a`, so it does not appear in the host's
  process list; Postgres scram-sha-256.
- **DB privileges** (optional, `POSTGRES_APP_USER`): api, maintenance and workers connect as a role
  with row privileges only (`SELECT`/`INSERT`/`UPDATE`/`DELETE`; no DDL, no `TRUNCATE`, no
  superuser, e.g. no `COPY … TO PROGRAM`) and do not receive the owner password; only `migrate` and
  `pg-backup` use the owner. `migrate` re-applies the role and its privileges after every upgrade.
  Without the variable, the shared owner account remains in use (OPERATIONS.md, "Restricted DB
  role"). → `app/db_roles.py`, `alembic/env.py`, `docker-compose.yml`
- **Prod fail-fast**: with `ENVIRONMENT=prod`, api, migrate, workers and `app.manage` refuse to
  start with an `app_secret_key` of fewer than 32 characters, empty/placeholder passwords or MinIO
  keys, `COOKIE_SECURE=false` or (with `OIDC_ENABLED=true`) the formerly shipped, publicly known
  dev client secret; the message names only field names. `/api/docs` and `/api/openapi.json` are
  then off.
  → `app/config.py`, `app/main.py`
- **Audit log** (own transaction, additionally as a log line) for local sign-in (success, failure
  with reason, lockout), logout, password change, 2FA on/off and account deletion (including wrong
  passwords and codes in the process: `reauth_failure`; 2FA also via the CLI `reset-totp`, there
  without a log line), SSO login and provisioning, account creation (`user_created`: bootstrap,
  `create-admin`, SSO), role/status changes by admins (also via `create-admin`, `via: cli`), data
  exports (`data_exported`), downloads of other users' transcripts by admins
  (`foreign_artifact_accessed`) and job events. With client IP (optionally only the network,
  `AUDIT_TRUNCATE_IP`), user agent and request ID (the client-controllable `X-Request-ID` only if
  it arrives exactly once and is ID-shaped: 8–64 characters from `A-Za-z0-9._:-`; otherwise a
  random UUID; all entries of a request carry the same one); e-mail addresses only as the
  pseudonymous reference `email_ref` (HMAC-SHA256 with a dedicated HKDF key from `app_secret_key`;
  `app.manage audit-ref --email …` finds the entries), never passwords/session IDs/CSRF/TOTP.
  The log line contains neither IP nor user agent. Migration `0006` converted older entries with
  plain-text addresses. Gaps: "Known limitations".
  → `app/audit.py`, `app/security/pseudonym.py`
- **Logs without personal data**: no uvicorn access log (client IP, full URL with query); instead
  one line per request with route template, status and duration. Notifications do not log a
  recipient. → `app/request_log.py`, `app/logging_config.py`

## Supply chain

- **Images**: third-party and base images as `name:tag@sha256:…` (multi-arch index digest) in
  Compose and `FROM` lines, as is the BuildKit frontend (`# syntax=` in `backend/Dockerfile`); CI
  (`scripts/check-image-pins.py`) rejects third-party images without a digest, also in
  `COPY --from` and `RUN --mount=…,from=…` and without a tag or registry path (`redis`), because
  only a name that a preceding `FROM … AS` declares counts as a build stage (it does not check
  whether tag and digest match). Updating and the rollback path: OPERATIONS.md, "Image pinning".
  CI, too, starts third-party images only by digest (it takes Caddy and Prometheus from
  `docker-compose.yml`; `ci.yml` pins the BuildKit daemon of the image builds). The only
  exception: the weekly and the manual run additionally check the Caddyfiles with the unpinned
  `caddy:2-alpine`, as an early warning ahead of Dependabot's bump (Caddyfiles mounted read-only,
  without secrets); pushes and pull requests use only the pinned image.
- **Python**: the base layer (API image, base of the CPU worker) comes from
  `backend/requirements.lock` (complete tree, wheels only, `pip --require-hashes`). CI allows only
  pins, hashes and comments in the lock, checks the pins against `pyproject.toml` and every hash
  against PyPI, and tests with exactly these versions; the API build fails on an outdated lock
  (`pip check`). The runtime images of the API and the CPU worker contain no pip (the GPU image
  keeps the pip of the NGC base). CI also checks the hashes of the GPU lock
  (`requirements-gpu.lock`) against PyPI; it does not build the GPU image. CI installs its own
  Python tools, too, only with hashes and only as wheels: ruff, pytest and testcontainers with
  their dependencies from `backend/requirements-dev.lock` (the base lock plus the dev tools,
  without building the project itself), pip-audit and the SAST tools from `ci/requirements-*.txt`
  (`make lock-ci`: only releases that are at least 7 days old; CI rejects younger pins).
  The job `locks` checks all these locks before any other job installs from them: pip obeys
  option lines such as `--extra-index-url`, and the code of an installed package runs in the job.
  Branch protection must also require `locks`, because GitHub reports a skipped job as
  successful. Dependabot compiles the `.txt` files in `ci/` with pip-compile instead of uv's
  universal resolution; so run `make lock-ci` on the branch of such a PR.
- **Frontend**: the image and CI install, via `npm ci --ignore-scripts`, exactly the tree from
  `package-lock.json`, without the dependencies' lifecycle scripts.
- **GPU image**: base via `NGC_TAG` + `NGC_DIGEST`; CI checks the CTranslate2 source tag for the
  values from `.env.example`/`.env.subpath.example` against the vetted commit (the build itself
  does not; manual check: docs/GPU.md).
- **Scans** (on push to `main`, on pull requests and weekly): pip-audit over both locks
  (`requirements.lock`, `requirements-gpu.lock`; over the GPU lock it ignores exactly the advisories
  of Pillow and transformers in the overview under "Known limitations", each only while the lock
  pins the affected version), `npm audit` over the whole frontend tree including dev dependencies
  (`moderate` and above; it runs even if a pip-audit step failed), Trivy over the api, CPU worker,
  frontend, backup and MinIO images and the PostgreSQL image (HIGH/CRITICAL with a fix; api,
  frontend, backup and MinIO blocking, worker and PostgreSQL reporting only), gitleaks over the entire Git history (false positives are listed with fingerprint and
  justification in `.gitleaksignore`). CI downloads the Trivy and gitleaks CLIs from the release and
  verifies them against a pinned SHA-256; Trivy takes neither its program nor its database from the
  Actions cache, which code from an earlier run could have written to. Trivy does not check the Go
  modules of programs that an Alpine package installs (MinIO server and client, age): these gates
  cover only the Alpine packages themselves. Of the third-party images from Compose, CI scans only
  PostgreSQL, at the digest that docker-compose.yml pins; Redis, Caddy, Prometheus and Keycloak are
  not scanned. Their open findings are listed under "Known limitations". CI runs with `contents: read` and actions pinned by SHA, every job with a time
  limit; a new push to a pull request cancels its older run (never runs on `main`, weekly runs or
  manual runs). The Pages workflow (`.github/workflows/pages.yml`), which publishes the project
  website, gives the token no permissions by default either: its build job reads the repository and
  the Pages settings (`contents: read`, `pages: read`), only its deploy job gets `pages: write` and
  `id-token: write`. Dependabot proposes updates weekly (no earlier than 7 days after release,
  minor/patch bundled per ecosystem); majors remain manual work. In a public repository, GitHub
  silently disables the weekly run after 60 days without activity (workflow status
  `disabled_inactivity`, no failing run). Without it, nobody checks the images, the GPU lock and the
  CTranslate2 tag for new advisories any more (the Dependabot alerts continue): check monthly with
  `gh workflow list --all` and re-enable it with `gh workflow enable ci.yml`.

## Static analysis (SAST)

The CI job `sast` checks the source code on every push to `main`, on every pull request, weekly
and manually; every finding that is not suppressed makes it fail. Bandit, Semgrep and zizmor come
from `ci/requirements-sast.txt` (fixed versions with hashes, wheels only, only releases that are at
least 7 days old; `make lock-ci`). In addition, ruff checks `backend/app` and `backend/tests` in
the job `backend` with the `S` rules (flake8-bandit).

- **Bandit** (Python): `backend/app`, `backend/alembic`, `backend/tests` and `scripts/`, all
  checks, every severity and every confidence (`--severity-level all --confidence-level all`).
  Configuration: `[tool.bandit]` in `backend/pyproject.toml`. A second run without
  suppressions (`--ignore-nosec`) checks with `scripts/check-bandit-suppressions.py` that every
  `# nosec` names exactly the findings of its own line (see "Suppressions"), and
  also makes the job fail on any file that Bandit could not check: a file that cannot be parsed
  with CI's Python (3.13) would otherwise be skipped by Bandit without an error.
- **Semgrep** (Python, TypeScript/React, Dockerfiles, Compose, GitHub Actions, shell): the
  registry rule sets `p/python`, `p/fastapi`, `p/react`, `p/typescript`, `p/javascript`,
  `p/dockerfile`, `p/docker-compose`, `p/secrets`, `p/owasp-top-ten`, `p/security-audit` and
  `p/github-actions` over all versioned files, tests included (`--error`;
  `--metrics=off`: no usage data to Semgrep; `--max-target-bytes=0`: no size limit above which
  Semgrep would skip a file without an error message). Semgrep does not recognise
  `backend/Dockerfile.gpu` as a Dockerfile because of its extension; for it, the first scan runs
  only the language-independent rules, and a second scan checks the file by name with
  `p/dockerfile` (a test requires this for every Dockerfile that Semgrep does not recognise; it
  recognises only names ending in `Dockerfile` or `dockerfile`). `.semgrepignore` excludes only
  generated and third-party content (`node_modules/`, build output, virtual environments); it
  replaces Semgrep's built-in list, which would have skipped the tests. The registry rule sets are
  not versioned: a newly published rule can make a run fail, including the weekly one, just as a
  new Trivy database can; then review the finding and fix it, or suppress it with a justification.
  Semgrep downloads them from semgrep.dev on every run (HTTPS, without an integrity pin); if the
  registry is unreachable or throttles, the job fails, also for Dependabot PRs: then re-run it.
  They cannot be copied into the repository; their licence (Semgrep Rules License v1.0) does not
  allow redistribution. `--error` fails only on findings; anything Semgrep could not parse or
  check appears only as a warning in the report. `scripts/check-semgrep-errors.py` therefore reads
  the JSON reports of both scans and makes the job fail on any such error, except for the known
  gap: in `backup/restore-probe.sh`, Semgrep's Bash parser skips arithmetic with a base prefix
  (`$((10#$days))` in `journal_days`); the rest of the file is checked. The script compares every
  skipped range that Semgrep reports with the text `10#`; if Semgrep skips anything else in the
  file, the job fails.
- **zizmor** (GitHub Actions): `.github/workflows/` and `.github/dependabot.yml`, offline (without
  a token and without the online audits), persona `auditor` (all audits); every finding, even an
  `informational` one, makes the job fail. Configuration: `.github/zizmor.yml`.

**Suppressions** are placed where the finding is, with the rule ID and a justification:

- Bandit: `# nosec B603  # <reason>`, with the reason after a second `#`, otherwise Bandit reads its
  words as test IDs. A `# nosec` applies not only to its own line but to the whole dict or the
  whole call that contains the value. Bandit drops test IDs it does not know, and a `# nosec` with
  no remaining ID switches off all tests for everything it covers. That is why it sits on the line
  of its finding and names exactly that line's test IDs, separated by spaces (from `B603,B607`
  Bandit reads only B607); a suppressed literal stands in a short statement of its own, not in a
  multi-line dict or call. A finding in a multi-line string is suppressed on the line where the
  string ends, if Bandit's range for the finding extends that far and no other `# nosec` comes
  before it in that range (Bandit reads only the first one there).
  `scripts/check-bandit-suppressions.py` checks this in the job `sast` against the run without
  suppressions and also reports a superfluous `# nosec`. B106 reports only the first password-like
  argument per call, B107 only the first password-like default value per function; each call and
  each function therefore gets at most one password as a literal
  (`backend/tests/test_sast_suppressions.py`).
- Semgrep: `# nosemgrep: <rule-id>` on the line or as a separate line directly above it, with the
  reason in the comment before it; in Dockerfiles always as a separate line, because a comment
  after `CMD [...]` would turn the exec form into a shell form. Semgrep recognises the marker
  regardless of case, also as part of a longer word and in the middle of prose, and reads rule IDs
  only directly after it; without them it applies to all rules.
  `backend/tests/test_sast_suppressions.py` therefore requires exactly the form
  `# nosemgrep: <rule-id>` in every versioned file.
- zizmor: `# zizmor: ignore[<Audit>]`.

This is permitted only for a verified false positive or for an accepted risk described here (for
example the root containers under "Known limitations", "Containers"): the reason says why the spot
cannot be exploited ("fixed argv list, no shell", "test value"), and every new suppression is
checked in review. Exceptions by configuration exist only for systematic cases, with a
justification in the file: `assert` (B101) in `backend/tests` (`backend/pyproject.toml`) and
zizmor's `anonymous-definition` (`.github/zizmor.yml`: the job IDs are the names of the status
checks).

To run it locally: CONTRIBUTING.md, "Static analysis (SAST)".

**CodeQL** (GitHub Code Scanning): the public repository runs GitHub's CodeQL default setup, which
is configured in the repository settings, not in a workflow: the languages GitHub Actions,
JavaScript/TypeScript and Python with the default queries, on every push to `main`, on pull requests
to `main` from branches of this repository (default setup skips pull requests from forks, whose
changes are scanned once merged) and weekly. Its results are under Security → Code scanning; the CI
jobs upload no SARIF results of their own. Every finding is fixed, or dismissed in GitHub with a
written reason under the same rule as a suppression: only a verified false positive or an accepted
risk, and the reason says why the spot cannot be exploited. Of the first findings, one was fixed: a
test looked for the host name `example.com` in audit rows
(`py/incomplete-url-substring-sanitization`) and now looks for `@example.com`; a unit test
(`backend/tests/test_sast_suppressions.py`) keeps host names out of substring tests in the Python
code. Three were dismissed:

- `py/clear-text-storage-sensitive-data` (won't fix): with `--set-password`, the manual E2E test
  `scripts/e2e_smoke.py` writes the new password into the existing Docker secret
  `secrets/bootstrap_admin_password`, which holds it in clear text by design.
- `py/clear-text-logging-sensitive-data` (won't fix): `make create-admin` prints a password it
  generated in the same run once, to the operator's terminal and not to a log, as that is the only
  way it reaches the operator; the account must change it at the first login.
- `py/weak-sensitive-data-hashing` (false positive): the HIBP check
  (`backend/app/security/hibp.py`) uses SHA-1 because the Pwned Passwords range API is keyed by
  it; only the first 5 hex characters leave the process, and stored passwords use Argon2id.

## Known limitations

- **Bundled Keycloak** runs in production mode (`start --optimized`, prebuilt image from
  `keycloak/Dockerfile`, `KC_HOSTNAME_STRICT`), but as a single node without a cluster
  (`KC_CACHE=local`). The supplied realm is a dev realm
  (callbacks to `app.localhost`, demo users `sso-admin` with the admin role and `sso-user`; Keycloak
  fills in the secret and the demo password from `secrets/` at the **first** import). `scripts/patch-keycloak-realm.py`
  generates a realm of your own (callbacks replaced, demo users removed; `--keep-demo-users` keeps them
  with the demo password as their SSO password). Imported realms are never updated. For
  production: external Keycloak (OPERATIONS.md).
- **Former dev client secret**: `keycloak/realm-skriptor.json` used to ship the
  OIDC client secret `dev-whisperx-oidc-secret-please-change`; it is publicly known. If it is still in
  `secrets/oidc_client_secret`, `make secrets` warns, and `scripts/patch-keycloak-realm.py` writes
  a new random secret there. A realm that has already been imported keeps the old secret until it is
  changed on the client in Keycloak (admin console or `kcadm.sh`). `ENVIRONMENT=prod` with
  `OIDC_ENABLED=true` does not start with the old value.
- **SSO roles and sessions**: The app adopts the role only at SSO login, not on refresh;
  anyone who loses the admin role in the IdP remains an admin until the next SSO login (session up to 24 h),
  so end their sessions in the IdP as well. A logout or an account lock in the IdP ends the app session only
  when the access token expires (no back-channel logout).
- **TOTP 2FA** is not enforced, not even for admins (no switch); no recovery codes and no
  reset via the UI. If the factor is lost, only someone with shell access to the api container
  can disable 2FA (`app.manage reset-totp`); existing sessions of the account remain valid. For
  SSO accounts the IdP's MFA policy applies (the supplied realm requires none).
- **No seamless rotation of `app_secret_key`**: The CSRF, TOTP and `email_ref` keys are
  separate HKDF subkeys of the same master key. A new master key makes stored
  2FA secrets unreadable (these accounts can no longer sign in) and invalidates the CSRF tokens of open
  sessions, and the `email_ref` values of older audit entries can no longer be matched to an address
  (`audit-ref`); re-encryption is not provided for. The emergency rotation (RUNBOOKS.md,
  "Rotating secrets") therefore disables 2FA for all accounts and ends all sessions. The
  read fallback for TOTP secrets from before the key separation remains in the code.
- **Tenant isolation only in the application**: no Postgres row-level security. Without
  `POSTGRES_APP_USER` (the default), the API, maintenance service, worker and migrations use one shared
  DB account (`POSTGRES_USER`, a superuser in the Postgres image); code execution in the api or in the worker
  (which decodes other users' media files) then reaches as far as DDL and `COPY … TO PROGRAM` in the
  Postgres container. Even with the restricted role, the api, maintenance service and worker can read and change all
  app data, including roles and the audit log (deletion runs and pseudonymisation need this).
- **Subpath mode = shared origin**: Skriptor shares its origin with all apps behind the same
  outer proxy host; `Path=`, the origin allowlist, CORS and `SameSite` do not separate these apps.
  Script code of a neighbouring app (or an XSS in it) can act on behalf of signed-in users.
  Put only trusted apps on the same origin; otherwise use multihost mode.
- **Targeted account lockout**: Anyone who knows an e-mail address can lock the local account for
  15 min with 10 failed attempts (unlock: `app.manage unlock --email …`). The lockout also applies
  to password changes and to turning 2FA on or off in running sessions; these sessions remain valid, however.
- **Lockout with parallel attempts**: The lockout status is read before the password or code check,
  and a failed attempt is counted only afterwards (at sign-in as well as for checks within the session).
  Attempts that are already in progress when the threshold is reached are still decided; someone guessing
  in parallel from many IP addresses can thus get a few attempts beyond the threshold.
- **Audit gaps**: not audited are `unlock`, role changes adopted at SSO login,
  rejected SSO logins, per-IP limit hits, uploads, users downloading their own transcripts, and
  admins viewing other users' jobs in the list and metadata (file name, status). Every retrieval
  of another user's transcript by an admin, by contrast, is logged (`foreign_artifact_accessed`):
  the download as well as the preview on the job page, which loads the transcript automatically. Of the rejected SSO logins,
  the callback logs only that of a deactivated account (`login_failure`); such an account gets
  no session. `audit_events` are deleted after `audit_days`, and the IP address and user agent in them
  after `audit_network_days`, but only in retention mode `on` (after an update, only once an admin
  has activated retention).
- **Object storage**: The API, migrate, maintenance and the worker share one MinIO service user with
  the same privileges (no separation per service; e.g. the worker would not need lifecycle privileges);
  presigned URLs contain its access key ID, not the secret. In multihost mode the S3 API
  is public and protected only by the signature. Until they expire (1 h), presigned upload URLs can be
  written more than once (in proxy mode only once): a repeated PUT after the source recording has been
  deleted creates it again, until the deletion run removes it as an orphaned object (after
  24 h); parallel proxy uploads and the storage per user are not limited (only the
  hourly limits).
- **Containers**: Caddy, MinIO, `minio-init`, the backup service
  `pg-backup` (mounts the volume `erasurejournal` read-only; `restore-probe` additionally gets `CHOWN`,
  `SETUID` and `SETGID` in its one-off container) and the one-off copy job
  `frontend` (images without `USER`; for MinIO and `minio-init`, `sh -c` replaces the entrypoint) run
  as root in the container, but without any capabilities except those named in OPERATIONS.md
  ("Container hardening").
  Apart from Caddy itself, only MinIO among them processes requests from the internet (the
  S3 API via Caddy in multihost mode, see "Object storage"), and the unmaintained MinIO release has
  open advisories: an exploit of a vulnerability in the server would run as root, without capabilities, with a
  read-only root filesystem and only on the internal network `data`. A fixed user for MinIO is still open; it
  needs a migration of the file owners in the volume `miniodata` and a way back for it.
  The api, migrate, maintenance and the worker (`USER app`, uid 10001), Redis (the
  entrypoint switches to uid 999), Postgres and the Keycloak DB (the entrypoint switches to the user
  `postgres`), Keycloak (uid 1000) and Prometheus (`nobody`) run without root. Keycloak has no `read_only` root filesystem
  (not yet tested read-only in production mode). The CI cannot test read-only operation of the GPU worker
  (fallback `WORKER_GPU_READ_ONLY=false`); its image contains the compiler toolchain
  (torch.compile/Triton), and the CI can neither build nor scan it. Postgres, Redis, MinIO and
  Keycloak have no memory limit. Prometheus has no health check; an
  `unhealthy` container is not restarted automatically. Like `/api/healthz`, `/api/readyz` is
  reachable without signing in and reports only `ok` or the error type for each service.
- **GPU memory with unified memory**: According to reports, GPU allocations do not count towards the
  cgroup limit; there, only `MAX_AUDIO_SECONDS`, `WHISPERX_BATCH_SIZE` (worker default),
  `USER_MAX_BATCH_SIZE`, the quotas and one job per worker limit the memory demand.
- **One host, no high availability**: Postgres, Redis and MinIO each run once without
  replication. Backups (profile `backup`) back up the app database, the bucket `transcripts` and
  optionally the Keycloak DB, encrypted with age, to `./backups/` on **the same host**; the operator
  sets up an off-site copy themselves. Not backed up are the bucket `uploads`,
  Redis and `secrets/` (without `app_secret_key` the TOTP secrets of a restore are unreadable). The
  backup service reads the bucket with the app's MinIO service user (whose privileges also include writing
  and deleting in both buckets); anyone who has the private age key can read all backups.
  During a run the copy of the bucket lies unencrypted in the container, on a
  tmpfs (RAM), and after a hard abort it stays there until the container is stopped.
  Deleted data usually remain in the sets for up to `BACKUP_KEEP` × `BACKUP_INTERVAL_SECONDS`
  (default 14 days; the admin area shows the window and warns if it outlasts the
  audit log), longer if parts of a set keep failing (the
  `BACKUP_KEEP` newest complete sets are kept). If the volume `erasurejournal` is lost together
  with `pgdata`, the unencrypted copy of the erasure journal in `./backups` (only
  with profile `backup`) contains all deletions except those of the last 5 minutes (during a
  backup run, until that run's dump of the app database).
- **Encryption at rest**: only the TOTP secret (Fernet) and the sets of the profile
  `backup` (age). Postgres, MinIO, Redis and logs are stored in plain text on the host;
  disk encryption is the operator's responsibility ([PRIVACY.md](PRIVACY.md),
  section 6).
- **Supply chain**: Not hashed, with transitive versions resolved by the build: torch (`TORCH_SPEC`) and
  the `[worker]` stack in the CPU worker (resolved against this torch, whisperx without dependencies;
  a `pip check` in the build only checks that everything fits together), in the GPU image the
  base dependencies from `pyproject.toml` (the ML layer, by contrast, is installed hashed and without
  resolution from `backend/requirements-gpu.lock`; its current version, with urllib3 2.8.1, was
  checked on the target hardware on 2026-12-21, alignment and diarization included, see GPU.md), and
  everywhere the build backend setuptools.
  Dependabot and GitHub alerts do not read the two locks; transitive pins move only with
  `make lock UV_ARGS=--upgrade` (schedule: CONTRIBUTING.md). pip-audit checks the two locks, not
  the packages that the CPU worker resolves at build time, and not the remaining packages of the NGC image.
  apt packages, NLTK data and model weights (from the HF Hub on first use) are not pinned by version
  or checksum; `backend/Dockerfile`, `frontend/Dockerfile`, `backup/Dockerfile` and
  `minio/Dockerfile` apply the Debian or Alpine security updates at build time (`apt-get upgrade`,
  `apk upgrade`), `backup/Dockerfile` also installs `age` and the MinIO client, and
  `minio/Dockerfile` the MinIO server and client from Alpine; these layers therefore depend on the state of the
  package sources and are not bit-for-bit reproducible. The CI rebuilds them on every run
  (`OS_UPGRADE_CACHE_BUST`); locally they stay in the build cache until a new value in `.env` or
  `--no-cache` renews them ([OPERATIONS.md](OPERATIONS.md), "Security updates on rebuild"); the
  GPU base image, the BuildKit frontend (`# syntax=` in `backend/Dockerfile`; Dependabot does not read
  that line), torch and the ML stack are updated by hand.
- **MinIO without upstream**: The project is archived, and its images `minio/minio` and `minio/mc`
  can no longer be pulled (Docker Hub: "repository does not exist"); fixes after October 2025
  exist only in the commercial successor. Skriptor therefore builds `skriptor/minio`
  (`minio/Dockerfile`) from the Alpine 3.25 packages `minio` (RELEASE.2025-10-15T17-29-55Z, the last
  community version; fixes GHSA-jjjj-jwhf-8rgr, CVE-2025-62506, high: privilege escalation via
  session policies) and `minio-client` (`mcli`, linked as `mc`), unmodified and built with Go 1.27.3.
  We chose this route because it leaves MinIO's code version almost unchanged and follows the pattern
  of `backup/`; a switch to a maintained S3 server (or a maintained fork)
  remains open, and it would also close the vulnerabilities without a fix. Open for this version:
  GHSA-xh8f-g2qw-gcm7 (medium, path traversal in the internal storage REST API, fixed only in
  a source revision from April 2026 that no community release contains) and, without a fix,
  GHSA-9c4q-hq6p-c237 and GHSA-hv4r-mvr4-25vw (high, writing objects without a valid signature
  via unsigned-trailer uploads), GHSA-3rh2-v3gr-35p9 (high, SSE metadata via replication headers)
  and GHSA-h749-fxx7-pwpg (high, memory DoS via S3 Select). In multihost mode the S3 API is
  public via Caddy (presigned PUT); every presigned URL contains the access key ID of the
  service user, so every signed-in user knows it. In this mode Caddy therefore rejects what triggers these
  vulnerabilities and what Skriptor never sends (the workarounds from the advisories themselves): uploads with
  `X-Amz-Content-Sha256: STREAMING-UNSIGNED-PAYLOAD-TRAILER` (GHSA-9c4q-hq6p-c237,
  GHSA-hv4r-mvr4-25vw), S3 Select (`?select`, `?select-type`; GHSA-h749-fxx7-pwpg), and it removes
  all `X-Minio-*` headers, including the replication headers (GHSA-3rh2-v3gr-35p9).
  GHSA-xh8f-g2qw-gcm7 affects the internal storage REST API under `/minio/` (`403` there) and also
  needs the root JWT. From the internal network (api, worker, `minio-init`, backup) the vulnerabilities remain
  reachable; in subpath mode (`STORAGE_PROXY_MODE=true`) only this network reaches MinIO. The
  critical GHSA-5cx5-wh4m-82fh (OIDC) and GHSA-jv87-32hw-hh99 (LDAP) do not affect Skriptor;
  MinIO runs here without OIDC and LDAP. The Go modules with which Alpine builds MinIO (as of the
  release) have known advisories that Trivy does not report because an Alpine package installs the programs:
  in the server about 20 modules (the number depends on the scanner), including golang.org/x/crypto 0.37.0, golang.org/x/net 0.39.0,
  google.golang.org/grpc 1.72.0, go-jose v4.1.0 and the OpenTelemetry SDK 1.35.0; in the client (`mcli`,
  also in the backup image) 8 modules, including x/crypto 0.40.0, x/net 0.42.0 and grpc 1.71.0 (among them
  the critical GHSA-p77j-4mvh-x3m3, which affects gRPC servers; `mcli` is only a client); in addition
  the standard-library advisories of Go 1.27.3: GO-2026-6859 (fixed in Go 1.27.4) and GO-2026-7037,
  GO-2026-7038, GO-2026-7039, GO-2026-7049, GO-2026-7051 and GO-2026-7052 (fixed in Go 1.27.5).
  Alpine 3.25 has had Go 1.27.4 since 2026-11-13 and Go 1.27.5 since 2026-12-09, but has not
  rebuilt the two packages since Go 1.27.3 (as of 2026-12-19). They are closed only by
  a new Alpine build (then set a new `OS_UPGRADE_CACHE_BUST`) or by switching the
  S3 server.
- **Packages of the NGC base image (GPU worker)**: The NGC image ships tools that the worker
  never imports and that no process in the container starts (it starts only Celery): Jupyter
  (jupyter-server, jupyterlab, notebook, nbconvert, mistune, tornado, bleach, soupsieve), black,
  pytest, werkzeug (TensorBoard), onnx, uv, pip, setuptools, wheel, fonttools, pygments and
  flash-attn. Advisories are known for their versions, some without a fix (mistune
  GHSA-8g87-j6q8-g93x, nbconvert GHSA-9754-6rhw-gj3h, jupyter-server PYSEC-2026-3472, flash-attn
  GHSA-7g5w-pq96-8c5w). `requirements-gpu.lock` replaces the packages that the worker loads (urllib3,
  certifi, anyio, filelock, fsspec, requests, protobuf, Pillow and msgpack, which kombu imports at
  start-up although Celery accepts only JSON here); bumping or removing the others changes
  the NGC layer and is part of the next check on the Spark. Its urllib3 is 2.8.1, as in the API and
  the CPU worker, which fixes GHSA-3964-798m-7ccq, GHSA-8qhf-47q9-4g2j, GHSA-rhw4-jf8v-p749 and
  GHSA-c576-wqhc-7pm8. 2.8.1 was adopted on 2026-12-21, before the 7-day cooling-off period had
  passed (it was released on 2026-12-15), as the maintainer's decision, because two of the high
  advisories can be reached here: GHSA-3964-798m-7ccq and GHSA-8qhf-47q9-4g2j (a negative chunk size
  or a gzip response with several members made a streamed read buffer without limit or repeat its
  data until memory ran out), and the worker reads the audio from MinIO through urllib3. The NGC
  torch 2.9.0a0 also has known advisories (fixed in torch 2.9.0 to 2.13, PYSEC-2026-139 without a
  fix; the worker loads only models from their usual sources and does not compile TorchScript); a
  newer torch needs a new NGC image that has been tested on the hardware (docs/GPU.md). The CI can
  neither build nor scan the GPU image.
- **Pillow and transformers (GPU and CPU worker)** (as of 2026-12-22): Two advisories that no path
  in Skriptor reaches stay open in both workers. The GPU lock pins Pillow 13.0.0 and transformers
  5.24.1; the CPU worker gets the same versions (Pillow unpinned through pyannote.audio and
  matplotlib, transformers through the `[worker]` pin). Pillow: GHSA-rr9w-vmjp-9cg9
  (CVE-2026-137940, medium; Pillow rates it low): an integer division or modulo of `INT32_MIN` by
  `-1` in `ImageMath` on a mode `I` image crashes the process (SIGFPE). Every release up to 13.0.0
  is affected; the fix is merged upstream but in no release yet. Only `PIL.ImageMath` loads the
  affected C module, and neither Skriptor nor a library of the worker stack calls it; the worker
  accepts only audio (ffprobe rejects a file without an audio stream, ffmpeg decodes it).
  transformers: GHSA-p9cj-vqc4-6qf6 (CVE-2026-145808, high): the optional HTTP server
  `transformers serve` ignores its `force_model` pin on `/load_model` and
  `/v1/audio/transcriptions`, so a client can load any model (code execution only with
  `trust_remote_code`). Nothing starts `transformers serve`: both workers run only Celery and
  publish no ports, and the api image has no transformers. 5.25.0 fixes it but needs the new
  package `kernels`, which `from_pretrained` uses by default; as the GPU image installs its lock
  with `--no-deps`, a bump alone would silently skip word alignment (`align_skipped`) for every
  language aligned through a Hugging Face Wav2Vec2 model (all but en, fr, de, es and it). The CI's
  pip-audit ignores both advisories for the GPU lock, each only while the lock pins the affected
  version; it does not check the packages that the CPU worker resolves at build time, and the
  worker's Trivy scan (report-only, findings with a fix only) gates neither. To close: transformers
  5.25.0 or later with `kernels` and `tomlkit` in the lock (and `USE_HUB_KERNELS=NO`), checked on
  the Spark, then a release; Pillow 13.1.0 once it is released and 7 days old, also checked on the
  Spark, then a release (the CPU worker, which resolves Pillow at build time, takes it with its
  next build). Each bump removes its exception from the CI.
- **Third-party images from Compose** (as of 2026-12-19): The CI scans only the PostgreSQL image
  (reporting only, at the pinned digest); Dependabot and GitHub alerts do not see their packages. Each is pinned to the newest digest of its tag that is
  older than 7 days (the cooling-off period that Dependabot also observes), except PostgreSQL and Keycloak,
  both adopted on 2026-12-19, before that period had passed: PostgreSQL's digest of 2026-12-16 (the tag's
  newer digest of 2026-12-17 differs only in its riscv64 image) and Keycloak 26.8.3 of 2026-12-15.
  Whatever is open is closed only by a new upstream build or a rebuild of our own.
  - **Caddy** `caddy:2.11.9-alpine@sha256:003a9780…`, the only service with host ports: The
    Caddy binary is built with Go 1.27.3 and has GO-2026-6859 (CVE-2026-97054): according to the advisory,
    a race in the `MaxBytesReader` of `net/http` can crash the HTTP/1 server, and
    `request_body max_size` uses this reader on the S3 site and for `/api/*`, both reachable from
    the internet, so a client on the internet can crash Caddy (Docker restarts it, `restart: unless-stopped`; running
    uploads are aborted). Like `minio` and `mcli`, the binary also lacks the standard-library fixes of Go 1.27.5
    (GO-2026-7037, GO-2026-7038, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052: net/http,
    mime/multipart, encoding/json). In addition: golang.org/x/net 0.60.0 (CVE-2026-78661, GO-2026-6860, GO-2026-6866),
    klauspost/compress 1.20.1 (GO-2026-6865), OpenTelemetry 1.46.0 (GO-2026-6974, GO-2026-6975),
    go-jose v3.0.5 (GHSA-4w3g-jfj2-cw2q, GHSA-mgcc-cww5-fp2q, GHSA-vvm8-gf78-28g4) and updates not yet
    applied in the Alpine 3.24.4 base image: OpenSSL 3.5.10 (CVE-2026-107494,
    CVE-2026-124709), busybox up to 1.37.0-r35 (the image has 1.37.0-r31: CVE-2026-140044, CVE-2026-38753, CVE-2026-38754, CVE-2025-60876, CVE-2026-124747, CVE-2026-38755), zlib 1.4, zstd, apk-tools.
    Of these busybox CVEs, the two in `wget` (CVE-2025-60876, CVE-2026-124747) cannot be reached:
    busybox `wget` is called only by the compose healthcheck, with the fixed URL
    `http://127.0.0.1:8099/` (plain HTTP) on the container's own loopback; that site answers `ok`
    without a redirect (no URL from outside, no control characters, no FTP).
    Neither a Caddy 2.11.10 nor a rebuilt image exists (last build
    2026-11-13). A self-built Caddy (official builder image with Go 1.27.5 and `xcaddy`,
    with `apk upgrade` on top as in `backup/`) would fix this, but would replace the upstream binary
    of the ingress, and it has not been implemented; until then the fix arrives with the next Caddy release
    or rebuild via Dependabot.
  - **PostgreSQL** `postgres:17.12-alpine@sha256:af0fdbc8…` (services `postgres` and
    `keycloak-db`, base of `backup/Dockerfile`, test container in `backend/tests/conftest.py`; CI
    scans it, reporting only): upstream's rebuild of the tag from 2026-12-16, on Alpine 3.25.1.
    PostgreSQL stays 17.12; ICU 78.1 → 78.3 changes no collation the databases use (they use the
    default libc provider, which has no collation version on musl). The rebuilds of 2026-12-08 and
    2026-12-16 closed the Alpine findings of the earlier digests: OpenSSL 3.5.10 (CVE-2026-107494,
    CVE-2026-124709 and others), busybox 1.38.0-r9 (CVE-2026-140044), libxml2 2.13.9-r5 and krb5
    1.22.4 (CVE-2026-131917, CVE-2026-131918, CVE-2026-137717, CVE-2026-138338, CVE-2026-144713,
    CVE-2026-144714, CVE-2026-144716, three of them rated high by NVD). Still open as of 2026-12-19
    (the image's SBOM checked against Alpine's security database; the CI scan shows what Trivy
    reports; OpenSSL 3.5.10 has no open entry there): busybox 1.38.0-r9 lacks the fixes of 1.38.0-r10
    to 1.38.0-r13: CVE-2026-38753 (use-after-free in `awk`, a denial of service through a crafted
    AWK script), CVE-2026-38755 (a crash of `ash` through a crafted script that nests function
    calls without limit), CVE-2025-60876 (`wget` sends control characters of a URL unchanged, so a
    crafted URL can inject request headers) and CVE-2026-124747 (heap overflow when `wget` resumes
    an FTP download from a malicious server). The services run no AWK or shell script from outside
    and never call `wget`. krb5 1.22.4 lacks the fix of 1.22.5 (CVE-2026-155441, published
    2026-12-19: an authenticated client can make kadmind free an invalid pointer during a password
    change); the image runs no kadmind, and both services authenticate network clients with
    passwords (`scram-sha-256`), not with Kerberos. `gosu` 1.20 is built with Go 1.24.6 (including the critical CVE-2025-68121, about
    60 standard-library advisories in total); it runs only in the entrypoint to switch from root
    to the user `postgres`, and it processes no input from outside. Both services are attached
    only to the internal network `data`. No build of the tag has a newer busybox or krb5 yet; gosu
    remains open until a gosu release built with a newer Go appears.
    `skriptor/backup` applies the Alpine updates itself and removes gosu.
  - **Redis** `redis:7.4.12-alpine@sha256:7f7d30b7…` (Alpine 3.22.8, built 2026-11-12): Missing are
    OpenSSL 3.5.10 (CVE-2026-107494, CVE-2026-124709), the busybox fixes up to 1.37.0-r24 (the
    image has 1.37.0-r20: CVE-2026-140044, CVE-2026-38753, CVE-2026-38754, CVE-2025-60876,
    CVE-2026-124747, CVE-2026-38755) and zlib 1.4. Neither a Redis 7.4.13 nor a newer build
    exists. Redis is attached only to the internal network `data` and requires a password. To close: a new
    upstream build via Dependabot, or a thin image `FROM <Pin>` with `apk upgrade` as in
    `backup/`.
  - **Keycloak** `quay.io/keycloak/keycloak:26.8.3-0@sha256:d4b6ba7b…` (profile `keycloak`):
    Keycloak 26.8.3 (image of 2026-12-15) fixes 23 Keycloak advisories, among them CVE-2026-127227
    (critical: account takeover after a login through an IdP; the supplied realm has none) and
    CVE-2026-112206 (memory exhaustion without authentication through the PAR endpoint, which Caddy
    passes on). Its libraries close GHSA-xxph-c9ww-hj94 (CVE-2026-102554) with Guava 33.7.2-jre from
    the Quarkus 3.40.2 BOM and the advisories of jackson-databind 2.21.7, the PostgreSQL JDBC driver
    42.7.13, ASM 9.10.1 and Vert.x 4.5.35 (CHANGELOG); the MariaDB driver 3.5.11 closes
    GHSA-fhx5-2xqw-2cgm, GHSA-h599-m3w5-9m7x, GHSA-grfq-r75j-rw9x, GHSA-4jq2-8v3c-97w8 and
    GHSA-wfxr-v78w-p49r of 3.5.10,
    a driver Keycloak does not use here, as `keycloak-db` is PostgreSQL (`KC_DB=postgres`). Its RHEL
    packages are those of the rebuild 26.8.2-5 (2026-12-14): compared with 26.8.2-4 only glibc
    moves, to 2.34-290.el9_9.2 (RHSA-2026:110819, CVE-2026-136270), and sqlite-libs keeps the fix
    3.34.1-12.el9_9 (read from the image's package database). Like every new Keycloak version, it
    migrates the realm data on its first start; going back to 26.8.2 needs the dump taken before
    (OPERATIONS.md, "Image pinning"). OpenJDK CVE-2026-91403 (intermediate CA certificates of
    eMudhra with weak keys were still trusted) is closed in this image: RHEL's OpenJDK has no CA
    store of its own but uses the system store from ca-certificates, and the image has
    ca-certificates 2026.2.92_v9.0.319-90.3.el9_8 (RHSA-2026:88459, CVE-2026-114406), which removes
    the root CAs that signed those intermediates. Red Hat resolves the issue for RHEL's OpenJDK with
    this update and marks java-21-openjdk in RHEL 9 "Will not fix" for CVE-2026-91403, so the
    image's java-21-openjdk-headless 21.0.13.1.2-1.2.el9 stays as it is. Still open: RHEL 9 packages
    for which Red Hat has no fix yet. quay.io's Clair has not scanned 26.8.3 yet; for 26.8.2-5,
    whose packages are the same, it lists pcre2 10.40-7.el9_8 with three high findings
    (CVE-2026-89161, CVE-2026-86145, CVE-2026-103111) and medium and low ones in glibc, libgcc,
    sqlite-libs, coreutils, sed, ncurses and zlib. Only libselinux links pcre2, and coreutils,
    findutils and sed use libselinux; the start script `kc.sh` runs them only on its own command
    line and settings, and the Java runtime depends on neither library. Also still open, as in
    26.8.2: OpenTelemetry API 1.62.0 (GHSA-ccrj-gw8r-854m, medium: quadratic CPU time when parsing a
    W3C `tracestate` header; fixed in 1.67.0). Keycloak's tracing is a build-time option, which
    keycloak/Dockerfile leaves at its default, off.
  - **Prometheus** `prom/prometheus:v3.13.7@sha256:51c6c8c4…` (only profile `observability`, only
    internal network): like 3.13.6, this release is built with Go 1.26.11 and so lacks the fixes of
    Go 1.26.12 (GO-2026-7037, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052; the last two
    also in golang.org/x/net 0.62.0). Its module list also contains go-openapi/swag/yamlutils 0.26.0
    (GHSA-hwp8-w8pv-xq8f: YAML aliases expanded without a limit); Prometheus reads YAML only from the
    two mounted files. No 3.13 release with these fixes exists yet; Dependabot proposes the next patch
    release. 3.13.6 was skipped: it exists only as `v3.13.6-distroless`, whose index labels every
    platform `linux/amd64`, so arm64 hosts cannot pull it.
  - **Backup image** (`skriptor/backup`, on Alpine 3.25 like its PostgreSQL base): `age` 1.4.0
    from Alpine is built with Go 1.27.4 and contains golang.org/x/crypto 0.55.0 (GO-2026-6354,
    GO-2026-6355: DoS via SSH channels; age only reads SSH keys and opens no SSH connection) as
    well as the standard-library advisories that Go 1.27.5 fixes (GO-2026-7037, GO-2026-7038,
    GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052: net/http, mime/multipart,
    encoding/json; age opens no network connection and processes only the backup's own data).
    `mcli` is the same package as in `skriptor/minio` (see "MinIO without upstream"), built with
    Go 1.27.3: it lacks the same standard-library fixes and also that of GO-2026-6859 (fixed in
    Go 1.27.4).
    Alpine 3.25 has no newer packages (as of 2026-12-19). Trivy reports neither (Alpine
    packages), so the image's blocking gate is green even though these programs are not free of
    advisories. `skriptor/frontend`, `skriptor/minio` and this image apply Alpine's updates when
    they are built (`apk upgrade`). On amd64, which the CI builds, they get busybox 1.38.0-r13,
    which fixes the four CVEs of the 1.38.0-r9 in their base images; on arm64 they still get
    busybox 1.38.0-r9, because Alpine has not updated its aarch64 package index for 3.25 since
    2026-12-15 (as of 2026-12-19). Of the three, only `skriptor/minio` calls busybox `wget`: in its
    compose healthcheck, with the fixed URL `http://127.0.0.1:9000/minio/health/live` (plain HTTP)
    on the container's own loopback, so the two `wget` CVEs (CVE-2025-60876, CVE-2026-124747)
    cannot be reached on arm64. This image's base already has krb5 1.22.4; on amd64 it also gets
    krb5 1.22.5 (CVE-2026-155441, see PostgreSQL), on arm64 not yet. A rebuild with a new
    `OS_UPGRADE_CACHE_BUST` picks up the busybox and krb5 fixes once that index has them.
- **Debian packages without a fix in the CPU worker**: For packages from Debian 13 (trixie) there are findings
  without a fix, including ffmpeg/libav* CVEs that Debian postpones for trixie (no DSA) and
  CVE-2026-6653 in libxml2, as well as several HIGH findings. The Trivy gate deliberately skips findings without a fix
  (`--ignore-unfixed`; the worker scan only reports anyway), and Dependabot and
  GitHub alerts do not see Debian packages. ffmpeg decodes the files uploaded by other
  users; the worker limits this (`-t`, `-fs` and a timeout,
  `app/transcription/pipeline.py`) and runs without root (uid 10001), without capabilities, with
  `no-new-privileges` and a read-only root filesystem. To close: as soon as trixie-security ships a fix,
  a rebuild with a new `OS_UPGRADE_CACHE_BUST` picks it up ([OPERATIONS.md](OPERATIONS.md),
  "Security updates on rebuild"); the CI builds this way on every run. This is how the critical
  CVE-2026-135736 in ffmpeg/libav* 7:7.1.5-0+deb13u1 closes: DSA-6684-1 (2026-12-05) fixed it in
  7:7.1.6-0+deb13u1.
- **Dependencies of the SAST tools** (`ci/requirements-sast.txt`, only in the CI job `sast`):
  Semgrep 1.189.0 pins `mcp==1.29.0` and `wcmatch~=8.3`, and there are
  advisories for both. mcp (GHSA-qx49-fqc8-xw99, GHSA-w4fh-qvv9-3v23,
  GHSA-5h93-6whr-6q8j, GHSA-rwrf-2pqf-9j8j, GHSA-84m7-p3x7-pcfv): vulnerabilities in the OAuth client, in the
  bearer check, the HTTP transports and the sessions of the MCP server; `semgrep scan` starts
  neither an MCP server nor an MCP client. wcmatch 8.5.2 (GHSA-53pm-wgxf-c6qf):
  polynomial runtime when matching a crafted file name against patterns with several
  `*`; at worst, such a file name in a pull request slows the job down until it reaches its
  time limit of 15 minutes. mcp 1.30.0
  and wcmatch 11.2 will only come with a Semgrep release that loosens the pins; until
  then the alerts are closed with this reason.
- **Dependencies in the GitHub Actions**: The actions pinned by SHA bundle npm packages
  that neither Dependabot alerts nor the CI's audits see (checked in each action's built `dist/`
  code, not only in its lock file). Every JavaScript action among them except actions/setup-node
  v7.2.0 (undici 6.29.1) bundles an undici affected by GHSA-2m5v-pch6-74hx (high: a function in
  `Agent`'s `tls` option, such as a custom `checkServerIdentity`, is dropped, while Node's default
  certificate checks still apply; no bundle contains a custom `checkServerIdentity`):
  actions/checkout v7.0.1 undici 6.27.0, actions/setup-python v7.1.0 6.29.0, astral-sh/setup-uv
  v10.4.2 6.24.1 and 8.11.0, docker/setup-buildx-action v4.4.1 and docker/build-push-action v7.4.0
  6.28.0, and in the Pages workflow, actions/configure-pages v6.0.0 5.28.4, actions/deploy-pages
  v5.0.1 5.28.2 and 6.19.2, and actions/upload-artifact v7.0.0 6.23.0 (called by the composite
  action actions/upload-pages-artifact). None of these copies is current (fixed: 6.29.2 and 8.14.1,
  of 2026-12-04), and each is in range of more undici advisories: those in GitHub's database and,
  since 2026-11-05, repository advisories of nodejs/undici that the database does not have yet. Per
  copy, the number of undici advisories in all and the high ones (medium and low ones are only
  counted): 6.29.1 (setup-node) 4, with GHSA-fgj4-8x8v-fqhm and GHSA-5p8q-mfqp-v63m (a redirect to
  another origin checks the certificate against the first host name; `EnvHttpProxyAgent` drops the
  TLS options for the target) and GHSA-h5rf-4xrf-76mc (a crafted HTTP/1.1 response ends the
  process); 6.29.0 (setup-python) 9, with these three and GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm
  and GHSA-xjj6-f33q-929c; 6.27.0 (checkout) 15 and 6.28.0 (Docker actions) 12, with these six and
  GHSA-rfgv-xxqx-mfg5; 6.24.1 (setup-uv) 17, with GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm,
  GHSA-xjj6-f33q-929c, GHSA-rfgv-xxqx-mfg5, GHSA-vxpw-j846-p89q, GHSA-fgj4-8x8v-fqhm and
  GHSA-5p8q-mfqp-v63m; 6.23.0 (upload-artifact) 22 and 6.19.2 (deploy-pages) 24, with
  GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm, GHSA-rfgv-xxqx-mfg5, GHSA-vxpw-j846-p89q,
  GHSA-f269-vfmq-vjvj, GHSA-v9p9-hfj2-hcw8, GHSA-vrm6-8vpv-qv8q, GHSA-fgj4-8x8v-fqhm and
  GHSA-5p8q-mfqp-v63m, 6.23.0 also with GHSA-xjj6-f33q-929c; 5.28.4 (configure-pages) 19 and 5.28.2
  (deploy-pages) 22, with GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm, GHSA-vxpw-j846-p89q,
  GHSA-v9p9-hfj2-hcw8 and GHSA-vrm6-8vpv-qv8q; 8.11.0 (setup-uv) 25, with GHSA-2m5v-pch6-74hx,
  GHSA-qrxm-fqhp-jwvm, GHSA-xjj6-f33q-929c, GHSA-fgj4-8x8v-fqhm, GHSA-5p8q-mfqp-v63m,
  GHSA-4w7w-5xrc-9h26, GHSA-qq8j-7v2v-3rwp, GHSA-8gc2-q8ww-ghwg, GHSA-mf4q-95qj-5v8f and
  GHSA-w33r-f3gw-3gch. Every pinned JavaScript action except actions/checkout, setup-node 7.2.0
  included, also bundles other packages with advisories of up to high severity,
  among them fast-xml-parser, minimatch, brace-expansion, smol-toml, lodash and uuid. Critical
  advisories affect two packages: handlebars 4.7.9 in both Docker actions (GHSA-8r5x-fm3f-whwj,
  GHSA-p8wg-vrv2-v86f: JavaScript injection through a crafted AST object or, with
  `allowProtoMethodsByDefault`, a crafted template; build-push-action compiles, without that
  option, only the template strings of its `context` and `build-contexts` inputs, which come from
  the workflow file, and setup-buildx-action compiles no input) and form-data 4.0.0 in
  deploy-pages (GHSA-fjxv-7rqg-78g4: predictable multipart boundary). trivy-action is a composite
  action without a bundle of its own, and the actions it would call (aquasecurity/setup-trivy,
  actions/cache) do not run, because the CI sets `skip-setup-trivy: true` and `cache: false`. The
  actions run only on GitHub runners against GitHub and the package registries: in `ci.yml` with
  `contents: read`; in `pages.yml` the build job also has `pages: read`, and only the deploy job
  has `pages: write` and `id-token: write`, which publishing the site requires. No action has a
  newer release with fixes; the fixes will come with new releases of the actions.

### Overview: known advisories that cannot currently be fixed

As of 2026-12-19, the Pillow and transformers rows as of 2026-12-22; the reasons and reachability
are given in the items above. Matching GitHub alerts are closed with the reason from this table.

| Component | Advisories | Why open | Closed by |
|---|---|---|---|
| MinIO server RELEASE.2025-10-15T17-29-55Z (`skriptor/minio`) | GHSA-9c4q-hq6p-c237, GHSA-hv4r-mvr4-25vw, GHSA-3rh2-v3gr-35p9, GHSA-h749-fxx7-pwpg (no fix), GHSA-xh8f-g2qw-gcm7 (fix in no community release) | project archived, no release with a fix; in multihost mode Caddy rejects the triggering requests, GHSA-xh8f needs `/minio/` (`403` there) and the root JWT | switch to a maintained S3 server |
| Go modules of the Alpine packages `minio`, `minio-client` (`mcli`), `age` | including golang.org/x/crypto, golang.org/x/net, google.golang.org/grpc (GHSA-p77j-4mvh-x3m3), go-jose v4, OpenTelemetry SDK; Go 1.27.3 (`minio`, `mcli`): GO-2026-6859, GO-2026-7037, GO-2026-7038, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052; Go 1.27.4 (`age`): the same without GO-2026-6859 | newest packages in Alpine 3.25, not yet rebuilt with Go 1.27.5; Trivy does not report them | new Alpine build, then a new `OS_UPGRADE_CACHE_BUST` |
| Caddy 2.11.9 (`caddy:2.11.9-alpine`) | Go 1.27.3: GO-2026-6859 (CVE-2026-97054), GO-2026-7037, GO-2026-7038, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052; Go modules: GO-2026-6860, GO-2026-6866, GO-2026-6865, GO-2026-6974, GO-2026-6975, GHSA-4w3g-jfj2-cw2q, GHSA-mgcc-cww5-fp2q, GHSA-vvm8-gf78-28g4; x/net: CVE-2026-78661; Alpine: CVE-2026-107494, CVE-2026-124709 (OpenSSL), CVE-2026-140044, CVE-2026-38753, CVE-2026-38754, CVE-2025-60876, CVE-2026-124747, CVE-2026-38755 (busybox), zlib | no Caddy release and no rebuild of the image; self-built Caddy not implemented | Caddy 2.11.10 or a rebuild (Dependabot) |
| PostgreSQL 17.12 (`postgres:17.12-alpine`, `sha256:af0fdbc8…`) | Alpine: busybox CVE-2026-38753, CVE-2025-60876, CVE-2026-124747, CVE-2026-38755; krb5 1.22.4: CVE-2026-155441; gosu (Go 1.24.6): CVE-2025-68121 and others | no build with busybox 1.38.0-r10 or later yet; krb5 1.22.5 exists only since 2026-12-19, in no build yet; gosu without a newer release | busybox and krb5: a later rebuild; gosu: new gosu release |
| Redis 7.4.12 (`redis:7.4.12-alpine`) | Alpine: CVE-2026-107494, CVE-2026-124709 (OpenSSL), CVE-2026-140044, CVE-2026-38753, CVE-2026-38754, CVE-2025-60876, CVE-2026-124747, CVE-2026-38755 (busybox), zlib 1.4 (not yet applied) | no Redis 7.4.13 and no rebuild | upstream rebuild or a self-built image with `apk upgrade` |
| Keycloak 26.8.3 (`26.8.3-0`) | RHEL 9: pcre2 CVE-2026-89161, CVE-2026-86145, CVE-2026-103111 and medium and low findings in glibc, libgcc, sqlite-libs, coreutils, sed, ncurses and zlib; OpenTelemetry API 1.62.0 (GHSA-ccrj-gw8r-854m) | Red Hat has no fixed packages yet; no Keycloak release with OpenTelemetry 1.67 | a Keycloak rebuild with fixed packages (Dependabot); a Keycloak release with OpenTelemetry 1.67 or newer |
| Prometheus 3.13.7 | Go 1.26.11: GO-2026-7037, GO-2026-7039, GO-2026-7049, GO-2026-7051, GO-2026-7052 (the last two also in golang.org/x/net 0.62.0); go-openapi/swag GHSA-hwp8-w8pv-xq8f | no 3.13 release with these fixes (as of 2026-12-19) | next 3.13 patch release (Dependabot) |
| Debian 13 in the CPU worker | ffmpeg/libav*: CVEs that Debian postpones for trixie (no DSA); CVE-2026-6653 (libxml2) and further HIGH findings without a fix | no fix in trixie-security | rebuild with a new `OS_UPGRADE_CACHE_BUST` after the Debian fix |
| NGC torch 2.9.0a0+nv25.10 (GPU worker) | GHSA-63cw-57p8-fm3p (CVE-2026-24747), GHSA-qfhq-4f3w-5fph, GHSA-rrmf-rvhw-rf47, GHSA-vgrw-7cvw-pwgx, PYSEC-2026-139 (no fix) | only with a new NGC image, which must be tested on the Spark | NGC update with a hardware test |
| Tools of the NGC image (GPU worker) | including mistune GHSA-8g87-j6q8-g93x, nbconvert GHSA-9754-6rhw-gj3h, jupyter-server PYSEC-2026-3472, flash-attn GHSA-7g5w-pq96-8c5w | part of the NGC layer, never loaded by the worker; removing them changes `Dockerfile.gpu` | next check on the Spark |
| Pillow 13.0.0 (GPU and CPU worker) | GHSA-rr9w-vmjp-9cg9 (CVE-2026-137940, no fix) | fix in no release yet (announced for 13.1.0); only `ImageMath` is affected, which nothing in the workers calls; the CI ignores it for the GPU lock while the lock pins 13.0.0 | Pillow 13.1.0, 7 days old, checked on the Spark, and a release |
| transformers 5.24.1 (GPU and CPU worker) | GHSA-p9cj-vqc4-6qf6 (CVE-2026-145808) | the fix in 5.25.0 needs the new package `kernels`, without which the GPU image skips alignment for most languages; only `transformers serve` is affected, which nothing starts; the CI ignores it for the GPU lock while the lock pins 5.24.1 | 5.25.0 or later with `kernels` in the lock, checked on the Spark, and a release |
| whisperx 3.8.7rc1 (package metadata) | an installation with dependencies pulls in torch 2.8.0: GHSA-63cw-57p8-fm3p, GHSA-qfhq-4f3w-5fph, GHSA-vgrw-7cvw-pwgx, GHSA-rrmf-rvhw-rf47 | whisperx pins `torch~=2.8.0`, and no release loosens this; both images install it with `--no-deps` (CONTRIBUTING.md) | whisperx release with loosened pins |
| npm packages in the GitHub Actions | undici, high (per copy in the item): GHSA-2m5v-pch6-74hx, GHSA-qrxm-fqhp-jwvm, GHSA-xjj6-f33q-929c, GHSA-rfgv-xxqx-mfg5, GHSA-vxpw-j846-p89q, GHSA-f269-vfmq-vjvj, GHSA-v9p9-hfj2-hcw8, GHSA-vrm6-8vpv-qv8q, GHSA-fgj4-8x8v-fqhm, GHSA-5p8q-mfqp-v63m, GHSA-h5rf-4xrf-76mc (the last three also in setup-node 7.2.0), GHSA-4w7w-5xrc-9h26, GHSA-qq8j-7v2v-3rwp, GHSA-8gc2-q8ww-ghwg, GHSA-mf4q-95qj-5v8f, GHSA-w33r-f3gw-3gch (undici 8.11.0 in setup-uv), plus medium and low ones; critical: handlebars GHSA-8r5x-fm3f-whwj, GHSA-p8wg-vrv2-v86f (Docker actions), form-data GHSA-fjxv-7rqg-78g4 (deploy-pages); further advisories, including fast-xml-parser, minimatch, brace-expansion, smol-toml, lodash and uuid | no newer action releases with fixes; no action passes a custom `checkServerIdentity`; handlebars compiles only template strings from the workflow file | new action releases |
| Semgrep dependencies in the CI job `sast` | mcp: GHSA-qx49-fqc8-xw99, GHSA-w4fh-qvv9-3v23, GHSA-5h93-6whr-6q8j, GHSA-rwrf-2pqf-9j8j, GHSA-84m7-p3x7-pcfv; wcmatch: GHSA-53pm-wgxf-c6qf | Semgrep 1.189.0 pins mcp 1.29.0 and wcmatch 8.x; MCP code does not run in the scan, and wcmatch at worst slows the job down | Semgrep release with loosened pins |

## Adversarial reviews & residual risks

Two multi-stage adversarial security reviews (find → independent verification) were carried out.
**Round 1:** 12 confirmed findings — all fixed. **Round 2** (after subpath/storage proxy/OIDC state):
6 confirmed findings — fixed:

- **OIDC login CSRF/fixation**: state bound to the browser (HttpOnly state cookie, checked in the callback).
- **X-Forwarded-For spoofing**: the edge Caddy overwrites XFF with the real client IP; the subpath Caddy accepts XFF
  only from `TRUSTED_PROXIES` (default `private_ranges`; in operation, narrow it to the network of the outer proxy) and
  passes exactly one client IP (`{client_ip}`) on to the API/Keycloak; the outer proxy overwrites XFF.
- **Upload size limit (TOCTOU)**: the worker downloads as a stream with a byte limit and aborts when the limit is exceeded.
- **TOTP replay**: sign-in codes are single-use (Redis timestep tracking).
- **Poison pill**: a redelivery counter aborts endless crash loops after 3 attempts.
- **GPU worker**: `cap_drop: ALL` added.

**Deliberately accepted residual risks (low):**
- **HF token and SMTP password optionally via `.env`** instead of a Docker secret — Compose then passes
  them as environment variables only to where they are needed (visible via
  `docker inspect`; protect `.env` with `chmod 600`): the HF token to the workers, the
  SMTP password to the workers and the API (approval e-mails in pilot mode). migrate and maintenance
  receive neither of them, and the API receives only the switch `DIARIZATION_ENABLED` instead of the token. To avoid
  this visibility: put the values in `secrets/hf_token` and `secrets/smtp_password` respectively and leave the
  variables in `.env` empty. An empty environment variable counts as not set
  (`env_ignore_empty`); a non-empty one takes precedence over the file. With the token in the file,
  set `DIARIZATION_ENABLED=true`, otherwise the web interface does not offer speaker recognition.
  `SMTP_USER` stays in `.env`. Sending e-mail is best-effort and never affects the
  job result; the e-mails contain the status and a link (the file name only with
  `NOTIFY_INCLUDE_FILENAME=true`), no transcripts, credentials or session data, and go only
  to confirmed addresses of accounts that have not turned them off (`app/notifications.py`).
- **Redis `CONFIG` enabled** — misuse already requires the Redis password (secret, internal network).
  For prod, `rename-command CONFIG ""` (comment in `redis/redis.conf`).
- **`FORWARDED_ALLOW_IPS`** (default: private ranges instead of `*`) — uvicorn accepts `X-Forwarded-*` only from
  private (Docker) peers and picks the rightmost untrusted XFF address; only an already
  compromised container on the internal network (e.g. the worker) could still spoof directly.

## Tests & CI

Backend tests (`backend/tests/`, pytest) cover the security-critical pure logic as unit tests
(password hashing/policy, CSRF tokens, TOTP, cookie scoping/CORS derivation, prod fail-fast,
OIDC role filter, OIDC token validation (signature and algorithm, `iss`/`aud`/`exp`, nonce) against a
test IdP, the app's security headers, CSP in the Caddyfiles, proxy header trust, schema validation,
download file names, `ffprobe` and bounded decoding, Keycloak realm and Caddyfiles, lock and
image pins, TLS verification when sending e-mail against a local test relay) and test the API in
integration tests against real PostgreSQL 17 + Redis 7 (testcontainers, pinned Compose images; MinIO
and the Celery broker as fakes): login/lockout, rate limits and the unlock CLI, CSRF/origin enforcement,
RBAC, tenant isolation (IDOR), admin protection rules (last admin, self-deletion, SSO roles),
SSO provisioning, SSO login from start to logout against the test IdP (state bound to the browser
and single-use, PKCE, rejected tokens, e-mail collision, return path, token refresh),
`create-admin`, quotas, the jobs API, the storage proxy (upload and download via the API, also in
subpath mode) and the deletion of jobs and accounts (two phases, running jobs, storage errors,
audit pseudonymisation, Redis leftovers; the storage's strict deletion functions as unit tests against
a simulated MinIO client), the erasure journal (one entry per deletion, mirroring and truncating the
file, replaying after a restore, migration `0007`), the privileges of the restricted DB role
(`POSTGRES_APP_USER`) and the backup service (`skriptor-backup` and `restore-probe` against stubs:
encryption of every file, retention according to `BACKUP_KEEP` including complete sets, copy of the
erasure journal, abort without plain-text leftovers, health check). A further integration test starts
the pinned Redis image with the command and hardening from `docker-compose.yml`: Redis runs as `redis`
without capabilities and takes over root-owned legacy data. The tests cover the backend (`app/`) and the
frontend (`src/`) line by line and branch by branch; the CI fails below 98%
(backend, lines and branches combined) or below 95% of the lines or of the branches
(frontend). CI (`.github/workflows/ci.yml`): ruff lint +
format, pytest (unit + integration) with the locked versions, frontend type check, Vitest,
frontend build, Compose validation across all profiles (including the wiring of `POSTGRES_APP_USER`),
`caddy validate` of both Caddyfiles, `scripts/test-kc-admin-block.sh`,
`scripts/test-caddy-log-redaction.sh`, the CTranslate2 tag check, and the scans from "Supply chain"
and the static analysis (job `sast`, "Static analysis (SAST)").
The browser E2E smoke test `scripts/e2e_smoke.py` runs manually against a running stack (not
in CI).
**Known limitation:** Not covered automatically are the OIDC flow against a real Keycloak
(the test IdP issues real RS256 tokens but replaces Keycloak itself), MinIO/presigned URLs, the
worker pipeline and the GPU image.
