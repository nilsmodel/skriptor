**English** · [Deutsch](de/RUNBOOKS.md) · [Français](fr/RUNBOOKS.md)

# Runbooks

Procedures for maintenance and incidents on a running stack: [Draining the worker](#draining-the-worker),
[Rotating secrets](#rotating-secrets), [Recovery](#recovery), plus the
[Operating limits](#operating-limits). Setup and configuration are described in
[OPERATIONS.md](OPERATIONS.md), the security model in [SECURITY.md](SECURITY.md).

## Preliminary notes

- Run all commands in the directory containing `docker-compose.yml`, `.env` and `secrets/`. They
  use the defaults: Compose project `skriptor` (volumes are named `skriptor_<name>`) and, with the
  bundled Keycloak, realm and client `skriptor`.
- The name and role of the app database (`POSTGRES_DB`, `POSTGRES_USER`) are configurable: default
  `whisperx`, in `.env.subpath.example` `skriptor`. The `psql` and `pg_restore` commands read
  both via `sh -c` from the environment of the `postgres` container and therefore run unchanged in
  both variants. The current values are shown by
  `docker compose exec postgres printenv POSTGRES_USER POSTGRES_DB`.
- In profile `gpu` the worker is called `worker-gpu`, in profile `cpu` `worker`. The commands refer
  to it as `"$W"` and abort as long as the variable is missing; set it once per shell:

  ```bash
  W=worker-gpu    # profile cpu: W=worker
  ```

- Steps chained with `&&` run only if the previous one succeeded. If a chain aborts, read the
  message and fix the cause before you continue.
- Paths such as `/api/readyz` are relative to `APP_PUBLIC_URL`, so in subpath mode they carry the
  prefix: `https://<host>/skriptor/api/readyz` (prefix from `BASE_PATH`).
- Name only services of active profiles: Compose also starts an explicitly named service when its
  profile is off (for example `pg-backup` without profile `backup`).
- Use `docker compose exec -T` whenever input or output is redirected (`<`, `>`, `|`).

## Draining the worker

Before any stop of the worker: restart or rebuild, update, secret rotation with a worker restart,
`docker compose down`, Docker update, host restart.

On `SIGTERM`, Celery still finishes the running job (warm shutdown). Compose waits at most
`WORKER_STOP_GRACE_PERIOD` (default 30 min) for it and then terminates the worker forcibly; until then
`docker compose up -d` does not start the other recreated containers either, so the API stays down
(OPERATIONS.md, "Updates and restarts without losing jobs (Drain)"). A host restart or Docker
update does not wait that long. A forcibly terminated job then keeps the status "Running" until the
broker redelivers it after the `visibility_timeout` (hard time limit plus 1 h, default about
7 h 40 min) and it starts from the beginning, or until it is ended as stuck (OPERATIONS.md,
"Stuck jobs"); after three aborts it counts as failed: "Job wiederholt abgebrochen" ("job
repeatedly aborted").

```bash
# 1. Stop starting new jobs (new jobs wait in the queue):
docker compose exec api celery -A app.transcription.celery_app.celery_app control cancel_consumer transcription
# 2. Wait until no job is running any more (output "- empty -"); repeat this to check:
docker compose exec api celery -A app.transcription.celery_app.celery_app inspect active
# 3. Maintenance, e.g. recreate the worker; a newly started worker accepts jobs again:
docker compose up -d --force-recreate "${W:?set W, see Preliminary notes}"
```

Without a restart (maintenance called off), the worker accepts jobs again like this:

```bash
docker compose exec api celery -A app.transcription.celery_app.celery_app control add_consumer transcription
```

- The commands run in the `api` container: its Celery app works without the ML stack and reaches
  the worker via Redis.
- Uploads and job creation remain possible; new jobs show "Queued" and run one after another
  once the maintenance is over. The queue also survives a restart of Redis or of the host (AOF in
  `redisdata`).
- Step 2 takes at most until the hard time limit of the running job (40 min above
  `MAX_AUDIO_SECONDS`, default 6 h 40 min), usually only minutes (GPU ~12× real time,
  [GPU.md](GPU.md)).
- Cross-check in the database: if it reports jobs with status `running` although `inspect active`
  is empty, they come from an earlier forced abort. `stuck-jobs` lists those whose worker no
  longer holds the lease (`--fail` sets them to "Failed"):

  ```bash
  docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' psql \
    -c "SELECT id, started_at FROM jobs WHERE status = 'running';"
  docker compose exec api python -m app.manage stuck-jobs
  ```

- Before stopping the whole stack, also choose a quiet period: in proxy mode, uploads pass through
  the API and would otherwise be aborted.

## Rotating secrets

Every service reads its secrets only at startup, and Compose does not notice changed files under
`secrets/` by itself. Basic pattern:

1. If the rotation restarts the worker: first [drain the worker](#draining-the-worker).
2. Move the old file aside and generate a new one. `make secrets` creates only missing files,
   in the same format and with the same permissions as at the first start. Of the passwords of
   the Keycloak admin, the bootstrap admin and the demo users, it prints only those it has just
   created, so at most the one being rotated (do not run it while sharing your screen); the
   others it names by their file only.

   ```bash
   S=redis_password    # name of the secret file
   mv "secrets/$S" "secrets/$S.old" && make secrets
   ```

3. Where the table requires it, change the counterpart (database role, client in the IdP).
4. Recreate the services listed in the table: `docker compose up -d --force-recreate …`.
5. Check (`docker compose ps`, `/api/readyz`, sign-in, a short job), then delete
   `secrets/$S.old`. Until then you can go back the same way: rename the file back, reset the
   counterpart, recreate the services.

`migrate` reads the app's secrets as well, but runs only during `up` and does not need to be
recreated separately.

| Secret | Recreate | Notes |
|---|---|---|
| `postgres_password` | `api maintenance "$W"` (profile `backup`: + `pg-backup`) | Change the role in the database first, see below. With `POSTGRES_APP_USER`, only `migrate` and `pg-backup` use this password; recreating the others does no harm. |
| `postgres_app_password` | `api maintenance "$W"` | A separate file only with `POSTGRES_APP_USER` (otherwise it is `postgres_password`). Before the restart, run `docker compose run --rm migrate`: it sets the role's new password (OPERATIONS.md, "Restricted DB role"). |
| `redis_password` | `redis api maintenance "$W"` | Sessions and queue are preserved (AOF). |
| `minio_access_key`, `minio_secret_key` | `minio minio-init` | Root credentials; only `minio` and `minio-init` use them. Always both. Objects, lifecycle rules and the service user are preserved; MinIO takes the credentials from the environment at every start. |
| `minio_app_access_key`, `minio_app_secret_key` | first `docker compose run --rm minio-init`, then `api maintenance "$W"` (profile `backup`: + `pg-backup`) | The app's service user; procedure, new access key and compromise: OPERATIONS.md, "Secrets". Presigned URLs already issued (multihost mode) become invalid. |
| `kc_db_password` | `keycloak` (profile `backup`: + `pg-backup`) | Change the role in `keycloak-db` first, see below. |
| `oidc_client_secret` | `api` | Regenerate it on the client in the IdP first, see below. |
| `app_secret_key` | `api maintenance "$W"` | Only if compromised, see below. The worker needs it for account deletions (`email_ref`). |
| `hf_token` | `"$W"` | Or `HF_TOKEN` in `.env`, see below. |
| `smtp_password` | `api "$W"` | Or `SMTP_PASSWORD` in `.env`, see below. |
| `keycloak_admin_password` | — | Takes effect only at Keycloak's first start (admin in realm `master`); after that, change the password in the admin console. |
| `bootstrap_admin_password` | — | Takes effect only as long as there is no user yet; users change their passwords in the app. |
| `keycloak_demo_password` | — | Takes effect only at the first realm import; change the demo users' passwords in Keycloak. Do not empty the file: if it (or `oidc_client_secret`) is empty, `keycloak` does not start. |

### Database passwords

`POSTGRES_PASSWORD_FILE` only takes effect when an empty data directory is initialised; on an
existing volume, you change the role. Drain the worker first. Inside the container, `psql`
connects locally without a password; the new password is passed via standard input, not on the
command line. The chain sets only a non-empty password (an empty one removes the role's password
in Postgres) and recreates the services only if `psql` has set it:

```bash
: "${W:?set W, see Preliminary notes}" \
  && mv secrets/postgres_password secrets/postgres_password.old && make secrets \
  && [ -s secrets/postgres_password ] \
  && printf "ALTER ROLE CURRENT_USER PASSWORD '%s';\n" "$(cat secrets/postgres_password)" \
  | docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1' \
  && docker compose up -d --force-recreate api maintenance "$W"    # profile backup: also pg-backup
```

Between `ALTER ROLE` and the restart, new connections with the old password fail (open ones remain
valid); the chain keeps this gap short. The same applies to the database of the bundled Keycloak;
during the Keycloak restart (about a minute) no SSO sign-in is possible:

```bash
mv secrets/kc_db_password secrets/kc_db_password.old && make secrets \
  && [ -s secrets/kc_db_password ] \
  && printf "ALTER ROLE keycloak PASSWORD '%s';\n" "$(cat secrets/kc_db_password)" \
  | docker compose exec -T keycloak-db psql -U keycloak -d keycloak -v ON_ERROR_STOP=1 \
  && docker compose up -d --force-recreate keycloak    # profile backup: also pg-backup
```

### OIDC client secret

From the regeneration in the IdP until the API restarts, SSO sign-ins fail, and open SSO sessions
end at the next token refresh (users sign in again). Local accounts are not affected. Therefore
run the steps immediately one after the other.

**External Keycloak or another IdP:** generate a new secret on the client `OIDC_CLIENT_ID`
(Keycloak: admin console → *Clients* → client → *Credentials* → *Regenerate*) and enter it so
that it does not end up in the shell history:

```bash
read -rs S    # paste the new secret, Enter
[ -n "$S" ] && mv secrets/oidc_client_secret secrets/oidc_client_secret.old \
  && printf '%s' "$S" > secrets/oidc_client_secret && chmod 644 secrets/oidc_client_secret \
  && docker compose up -d --force-recreate api
unset S
```

**Bundled Keycloak:** the block prompts for the Keycloak admin password; the new secret reaches
the host via a file in the container, not via the screen. If the bootstrap admin has been
renamed or replaced by a permanent admin, pass that admin's name to `--user` instead of
`"$KC_BOOTSTRAP_ADMIN_USERNAME"`.

```bash
docker compose exec keycloak bash -c '
  set -eo pipefail
  K=/opt/keycloak/bin/kcadm.sh; C="--config /tmp/kcadm.config"
  trap "rm -f /tmp/kcadm.config" EXIT
  $K config credentials $C --server "http://localhost:8080${KC_HTTP_RELATIVE_PATH%/}" \
    --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME"
  ID=$($K get clients -r skriptor $C -q clientId=skriptor --fields id --format csv --noquotes)
  [ -n "$ID" ]
  $K create clients/$ID/client-secret -r skriptor $C
  $K get clients/$ID/client-secret -r skriptor $C --fields value --format csv --noquotes \
    | tr -d "\r\n" > /tmp/oidc_client_secret
  [ -s /tmp/oidc_client_secret ]' \
  && docker compose cp keycloak:/tmp/oidc_client_secret secrets/oidc_client_secret.new \
  && [ -s secrets/oidc_client_secret.new ] \
  && mv secrets/oidc_client_secret secrets/oidc_client_secret.old \
  && mv secrets/oidc_client_secret.new secrets/oidc_client_secret \
  && chmod 644 secrets/oidc_client_secret \
  && docker compose up -d --force-recreate api
docker compose exec keycloak rm -f /tmp/oidc_client_secret
```

If a step fails (for example the sign-in of `kcadm`), `secrets/oidc_client_secret` remains
unchanged. If it fails only after `create …/client-secret`, the new secret is already in effect
in Keycloak: read it in the admin console and enter it as for the external Keycloak.

### HF token and SMTP password

Both are stored either in `.env` (`HF_TOKEN`, `SMTP_PASSWORD`; a non-empty value there takes
precedence) or in `secrets/hf_token` or `secrets/smtp_password` respectively (then leave them
empty in `.env`; OPERATIONS.md, "Secrets"). Enter the new value in the same place (Hugging Face: a
token with read permission and access to the pyannote models), drain the worker and recreate the
services that use it: the token is used only by the worker, the SMTP password by the worker and
the API.

```bash
docker compose up -d --force-recreate api "${W:?set W, see Preliminary notes}"
```

Test a short job with speaker recognition, or check the e-mail delivery in the worker log; only
then revoke the old token or disable the old password.

### app_secret_key (emergency only)

From `app_secret_key`, the app derives the keys for the CSRF tokens, for the stored 2FA secrets and
for the pseudonymous e-mail references (`email_ref`) in the audit log and in the login lockouts;
session IDs and password hashes do not depend on it. A new key therefore invalidates the CSRF
tokens of all open sessions (write requests and signing out fail with `403`) and makes the stored
2FA secrets unreadable (sign-in for these accounts ends with a server error). For a given address,
`make audit-ref` then only finds entries from the rotation onwards, and active lockouts lapse.
Re-encryption is not provided for, and after a compromise the 2FA secrets are considered exposed
anyway. Therefore: first complete ongoing investigations with `make audit-ref`,
[drain](#draining-the-worker) the worker, disable 2FA for all accounts, end all sessions, then
replace the key.

```bash
# After the drain; no sign-ins, deletion runs or jobs during the switch:
docker compose stop api maintenance "${W:?set W, see Preliminary notes}"
# Note the accounts with 2FA; they set up 2FA again afterwards:
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' psql \
  -c "SELECT email FROM users WHERE totp_enabled;"
# Disable 2FA, end all sessions (FLUSHDB and KEYS are disabled in redis/redis.conf),
# replace the key, start api, maintenance service and worker with the new key:
: "${W:?set W, see Preliminary notes}" \
  && docker compose exec -T postgres \
    sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 "$@"' psql -c \
    "UPDATE users SET totp_enabled = false, totp_secret_enc = NULL WHERE totp_enabled OR totp_secret_enc IS NOT NULL;" \
  && docker compose exec -T redis sh -c 'export REDISCLI_AUTH="$(cat /run/secrets/redis_password)"
    for p in "sess:*" "usess:*"; do
      redis-cli -n 0 --scan --pattern "$p" | xargs -r -n 500 redis-cli -n 0 unlink >/dev/null
    done' \
  && mv secrets/app_secret_key secrets/app_secret_key.old && make secrets \
  && [ -s secrets/app_secret_key ] && docker compose up -d --force-recreate api maintenance "$W"
```

Afterwards delete `secrets/app_secret_key.old`; all users sign in again. Unlike
`make reset-totp`, the SQL reset writes no audit entry, so record the rotation in the operations
log. The worker needs the key for account deletions (`email_ref`): when the last job of an account
that is being deleted ends, the worker completes the deletion and finds the account's audit entries
and login lockout via the `email_ref`. With the old key it would miss those created under the new
one; that is why it restarts here together with api and the maintenance service (afterwards it
accepts jobs again). A dump from before the rotation contains 2FA secrets under the
old key; after restoring it, run the same `UPDATE users …`.

## Recovery

### What is stored where

| Volume / path | Contents | Loss means | Backed up by |
|---|---|---|---|
| `pgdata` | App database: accounts, password hashes, 2FA secrets (encrypted), jobs, audit log, runtime settings, erasure journal | all accounts and job data | profile `backup` |
| `miniodata` | uploaded media (bucket `uploads`) and transcripts (`transcripts`) | results and uploads not yet processed | transcripts: profile `backup`; uploads: not backed up (only needed until the end of the job) |
| `kcdata` | profile `keycloak` only: realms, SSO accounts, client secret | SSO accounts and settings | profile `backup` with `BACKUP_KEYCLOAK_DB=true`, otherwise a dump, see below |
| `erasurejournal` | erasure journal of the maintenance service (UUIDs of deleted accounts and jobs) | on its own nothing (the service rewrites the file from the table); together with `pgdata`: deletions since the dump can only be replayed from a copy | copy `backups/erasure-journal.jsonl` (profile `backup`) |
| `redisdata` | sessions, queue, lockout and rate counters (AOF) | users sign in again; unfinished jobs get stuck (see below) | not needed |
| `modelcache` | Whisper, alignment and pyannote models, CUDA JIT cache | a new download at the first job (several GB) | not needed |
| `caddy_data` | internal CA and certificates, or ACME account | new internal CA (anyone who trusted it must trust the new one); ACME issues new certificates | optional |
| `caddy_config`, `spa_dist`, `apicache` | Caddy runtime data, built SPA, temporary storage for proxy uploads | nothing, regenerated | not needed |
| `./secrets/`, `.env` | credentials, configuration | Without the matching `app_secret_key`, the 2FA secrets in a dump are unreadable. | keep separate from the backups and encrypted |
| `./backups/` | sets from profile `backup` (encrypted with age), copy of the erasure journal | — | copy to another host; keep the private age key separately from them |
| `./backups-pre-update/`, `./backups-keycloak/` | unencrypted dumps: app and Keycloak database before an update, and Keycloak database, respectively | — | keep only briefly; if they leave the host, encrypt them yourself |

### App database

Restoring the encrypted sets from profile `backup` (`backups/whisperx-<timestamp>.dump.age`
together with the Keycloak database and transcripts) is covered in [OPERATIONS.md](OPERATIONS.md),
"Backups" → "Restore", with a restore probe and replaying the deletions. The chain here applies to
**unencrypted** dumps in `pg_dump -F c` format: the app dump from before an update
(`backups-pre-update/<timestamp>-app.dump`), your own dumps and the `backups/whisperx-*.dump`
files of older versions. They can be restored with the same or a newer release: `migrate`
upgrades an older schema. A dump from a newer release does not fit older images (`migrate` does
not know its revision). Running jobs are lost during the restore; if there is time,
[drain](#draining-the-worker) the worker first. Before anything else, while the database is still
readable, export the erasure journal. The chain then stops api, the maintenance service and the
worker, checks the dump, only then recreates the database, upgrades it to the current schema and
marks unfinished jobs as failed:

```bash
ls -1t backups-pre-update/*-app.dump backups/*.dump 2>/dev/null | head -n 3    # newest dumps
DUMP=backups-pre-update/20261203-020000-app.dump        # enter the chosen dump
EXPORT=backups/erasure-export-$(date +%Y%m%d-%H%M%S).jsonl
make erasure-export FILE="$EXPORT"    # back up the erasure journal; fails if the database is lost
# Profile backup: also stop pg-backup in the next line (otherwise it would write half a set).
docker compose stop api maintenance "${W:?set W, see Preliminary notes}" \
  && docker compose exec -T postgres pg_restore --list < "$DUMP" > /dev/null \
  && docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1 \
       -c "DROP DATABASE $POSTGRES_DB WITH (FORCE)" -c "CREATE DATABASE $POSTGRES_DB OWNER $POSTGRES_USER"' \
  && docker compose exec -T postgres \
       sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --exit-on-error' < "$DUMP" \
  && docker compose run --rm migrate \
  && docker compose exec -T postgres \
       sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 "$@"' psql -c \
       "UPDATE jobs SET status = 'failed', stage = 'failed', finished_at = now(),
          error = 'Durch eine Wiederherstellung abgebrochen. Bitte erneut starten.'
        WHERE status IN ('pending', 'queued', 'running');"
```

The last statement marks jobs that are unfinished in the dump as failed: there is no longer a
matching entry for them in the queue. Then, still without the maintenance service, check the
retention of the restored database and replay the deletions since the dump (count first, then
execute; OPERATIONS.md, "Backups" → "Restore", steps 7 and 8), end all sessions and start the
stack:

```bash
docker compose run --rm --no-deps maintenance python -m app.manage retention preview
make erasure-replay DRY_RUN=1
make erasure-replay FILE="$EXPORT"    # if the export was empty (database lost): without FILE
docker compose exec -T redis sh -c 'export REDISCLI_AUTH="$(cat /run/secrets/redis_password)"
  for p in "sess:*" "usess:*"; do
    redis-cli -n 0 --scan --pattern "$p" | xargs -r -n 500 redis-cli -n 0 unlink >/dev/null
  done'
docker compose up -d
docker compose exec api python -m app.manage list-users
```

- The database is recreated instead of being overwritten with `pg_restore --clean`: this leaves no
  tables of a newer release behind on which `migrate` would then fail, and `WITH (FORCE)` closes
  forgotten connections. With a restricted DB role (`POSTGRES_APP_USER`) and a dump from another
  cluster, also pass `--no-privileges` to `pg_restore`; `migrate` grants the role's privileges
  again (OPERATIONS.md, "Restricted DB role").
- If Postgres no longer starts because of a damaged volume: `docker compose rm -sf postgres`
  and `docker volume rm skriptor_pgdata` (deletes the data permanently), then
  `docker compose up -d postgres` creates an empty database; after that, proceed as above.
- Everything after the dump is lost: new accounts and jobs, password and role changes,
  2FA setups, deactivations, approvals in pilot mode and changed retention periods. Redo
  security-relevant changes (deactivated accounts, changed passwords, revoked admin privileges,
  rejected approval requests) immediately after the start.
- Accounts and jobs deleted after the dump come back with it; replaying the deletions above
  removes them again. If you restore the dump to undo an accidental deletion, first remove the
  account or job from the journal (`make erasure-forget`, OPERATIONS.md, "Backups" → "Restore").
- Sessions in Redis survive the restore. Without the Redis block above, open sessions would
  immediately regain the privileges from the dump, such as an admin role revoked since then. After
  that, for SSO accounts the IdP checks the new sign-in; for local accounts only redoing the
  security-relevant changes right after the start helps (see "Everything after the dump is lost"
  above).
- Transcripts of jobs created after the dump remain in MinIO, but without an entry in the database;
  the maintenance service removes them as orphaned objects (if there are unusually many, only
  after confirmation, OPERATIONS.md, "Backups" → "Restore", step 9). Conversely, downloads of jobs
  from the dump whose files have since been deleted respond with `410 Gone`.
- The 2FA secrets in the dump need the `app_secret_key` from the time of the dump.

### Keycloak database

Profile `keycloak` only. With profile `backup` and `BACKUP_KEYCLOAK_DB=true`, it is contained,
encrypted, in every set (restore: OPERATIONS.md, "Backups" → "Restore", step 4). Otherwise take a
dump, e.g. daily via the host's cron (run it in the project directory; in the crontab write `%` as
`\%`), and delete old dumps yourself. The dumps go in a directory of their own: `./backups/`
should contain only encrypted sets, and on Linux Docker creates it for `pg-backup` with owner
`root`.

```bash
mkdir -p -m 700 backups-keycloak
docker compose exec -T keycloak-db pg_dump -U keycloak -d keycloak -F c > "backups-keycloak/keycloak-$(date +%F).dump"
```

Restore with the same or a newer Keycloak version (an older one fails on the migrated schema,
see OPERATIONS.md, "Image pinning"):

```bash
KCDUMP=backups-keycloak/keycloak-2026-12-03.dump        # enter the chosen dump
docker compose stop keycloak \
  && docker compose exec -T keycloak-db pg_restore --list < "$KCDUMP" > /dev/null \
  && docker compose exec -T keycloak-db psql -U keycloak -d postgres -v ON_ERROR_STOP=1 \
       -c 'DROP DATABASE keycloak WITH (FORCE)' -c 'CREATE DATABASE keycloak OWNER keycloak' \
  && docker compose exec -T keycloak-db pg_restore -U keycloak -d keycloak --exit-on-error < "$KCDUMP" \
  && docker compose up -d keycloak
```

The client secret is then the one from the dump and must match `secrets/oidc_client_secret`.

### Total loss

1. Check out the same release and restore `.env` and `secrets/` from the separate backup,
   **before** `make secrets` or `make up`: both regenerate missing secrets, and a new
   `app_secret_key` does not match the dump. Retrieve `./backups` from the off-site copy.
2. Build the images, or load a saved GPU image (see [Operating limits](#operating-limits)).
3. Start only the databases and MinIO; `minio-init` creates the buckets and the service user in
   the process:

   ```bash
   docker compose up -d postgres minio-init    # profile keycloak: also keycloak-db
   ```

4. Restore: a set from profile `backup` following OPERATIONS.md, "Backups" → "Restore",
   steps 3 to 6 (app database, Keycloak database, transcripts, open jobs), otherwise
   unencrypted dumps with the chains above; in each case skip the block that follows (end
   sessions, start the stack): Redis is empty, and the stack only starts in step 6. Without
   profile `backup`, the transcripts can only be recovered from your own MinIO backup, and this
   must happen before step 6; otherwise the downloads of the restored jobs do not work.
5. Replay the deletions: the volume `erasurejournal` was lost with the host, so use the copy from
   the backup; count first, then execute:
   `make erasure-replay FILE=backups/erasure-journal.jsonl DRY_RUN=1`, then without `DRY_RUN`.
6. `docker compose up -d` and check: `docker compose ps`, `/api/readyz`, sign-in locally and via
   SSO, a short job.

Rehearse a restore regularly on a test system (for the sets, also `make restore-probe`): only then
can you be sure that backups, keys, secrets and procedure fit together.

## Operating limits

Skriptor is a **single-node stack**: every service runs once, without replication and without
automatic failover; maintenance on the host means an outage. After a crash or host restart, the
containers start by themselves (`restart: unless-stopped`).

### Outages

| Failing component | Consequence |
|---|---|
| Host or Docker | everything; a running job is aborted as described under [Draining the worker](#draining-the-worker) |
| `caddy` or the outer proxy | access from outside; the worker keeps processing running and waiting jobs |
| `api` | web interface and API; the worker keeps working through running and waiting jobs |
| `maintenance` | deletion runs, completing pending account deletions, ending stuck jobs and the lifecycle rules are suspended; after the restart the service catches up on them |
| `postgres` | sign-in and all API calls, `/api/readyz` reports `503`; running jobs can fail |
| `redis` | sign-in and all authenticated calls, `/api/readyz` reports `503`. After the restart, sessions and queue are back (AOF, loss at most about 1 s) |
| `minio` | upload, download and processing (jobs fail), `/api/readyz` reports `503` |
| Worker | only processing: jobs wait in the queue and then run one after another |
| `keycloak` or external IdP | SSO sign-in; open SSO sessions get server errors from the next token refresh (Keycloak default: 5 min) until the IdP is back; local accounts are not affected |
| `pg-backup` | new sets; the container becomes `unhealthy` at the next health check, the log shows `BACKUP FAILED` |

### Recovery objectives

Guideline values; the operator sets the objectives and verifies them with a restore probe.

- **RPO for the app database and transcripts:** at most `BACKUP_INTERVAL_SECONDS` (default 24 h), only
  with profile `backup` and only if the sets survive the loss of the host (copy them away
  regularly, keep the private age key separately). The newest `BACKUP_KEEP` sets are
  retained.
- **RPO for the Keycloak database:** the same with `BACKUP_KEYCLOAK_DB=true`, otherwise the interval
  of your own dumps (see [Recovery](#recovery)).
- **Source recordings** (bucket `uploads`) are not backed up: for jobs that were not yet finished
  at the time of the loss, users upload the files again.
- **Redis** is not backed up: a loss costs the sessions and the queue; then mark unfinished jobs
  as failed, as after a restore.
- **RTO:** manual, typically hours: host with Docker (for the GPU worker including the NVIDIA
  driver and Container Toolkit), images, restore, model download at the first job. The rebuild of
  the GPU image takes longest (CTranslate2 is built from source); a saved image avoids it:

  ```bash
  docker image ls skriptor/worker-gpu                                 # read the tag (IMAGE_TAG)
  TAG=0.3.0
  docker image save "skriptor/worker-gpu:$TAG" | gzip > "worker-gpu-$TAG.tar.gz"
  gunzip -c "worker-gpu-$TAG.tar.gz" | docker image load             # on the new host
  ```

  On the new host, then build only the other self-built images (`docker compose build api frontend`,
  with the profiles also `keycloak` or `pg-backup`) and start with `docker compose up -d --no-build`:
  an `up` without `--no-build` also rebuilds the loaded GPU image (`pull_policy: build`,
  OPERATIONS.md, "Image pinning").

### Throughput and capacity

- **One worker, one job at a time** (`--concurrency=1`): jobs run strictly one after another, and
  the waiting time grows with the queue. On the GPU (GB10) ~12× real time ([GPU.md](GPU.md)), on
  the CPU many times slower. More throughput only with additional GPUs and workers
  (OPERATIONS.md, "Scaling").
- **Per file:** `MAX_UPLOAD_BYTES` (default 5 GiB) and `MAX_AUDIO_SECONDS` (default 6 h). A job gets
  a soft abort 30 min beyond `MAX_AUDIO_SECONDS` after its start and a hard abort 40 min beyond it.
- **Per user** (admins excepted): `MAX_ACTIVE_JOBS_PER_USER`, `UPLOAD_RATE_PER_HOUR`,
  `JOB_RATE_PER_HOUR`, `USER_MAX_BATCH_SIZE`. Storage space per user and concurrent uploads
  are not limited.
- **Disk space:** MinIO holds uploads and transcripts until they expire, `apicache` holds every
  running proxy upload in full, `modelcache` the models (several GB), `./backups/` the sets
  (`BACKUP_KEEP` per type, up to twice as many during persistent partial failures). For every run,
  `pg-backup` copies the bucket `transcripts` into its memory (tmpfs). A full disk makes uploads
  and backups fail; there is no disk space warning.
- **Monitoring:** all long-running services except Prometheus have health checks, and
  `/api/readyz` checks Postgres, Redis and MinIO. However, Docker does not restart an `unhealthy`
  container, and there is no Alertmanager: the alert rules of profile `observability` are shown
  only by Prometheus itself (OPERATIONS.md, "Observability"). Check regularly:

  ```bash
  docker compose ps                                                   # STATUS: (healthy)
  curl -k "https://<app>/api/readyz"              # subpath mode: https://<host>/skriptor/api/readyz
  docker compose logs --since 24h pg-backup | grep 'BACKUP FAILED'    # profile backup
  docker compose exec api python -m app.manage stuck-jobs             # stuck jobs
  df -h /var/lib/docker                                               # Docker data directory
  ```

### Deliberately not provided

- **High availability** (see above).
- **Recovery codes for 2FA:** if an authenticator is lost, an admin with shell access disables
  2FA, `make reset-totp EMAIL=…` (OPERATIONS.md, "Health / operations").
- **Process recycling in the worker:** the Celery child process persists so that the model stays
  loaded. If the worker's memory grows over weeks (`docker stats`), restart it during a quiet
  period; [drain](#draining-the-worker) it first.
- **Prebuilt images:** no images are published; all of them, including the GPU image, are built
  with `docker compose build` on your own host.
- **API error texts** exist only in German; the English web interface shows them untranslated.
