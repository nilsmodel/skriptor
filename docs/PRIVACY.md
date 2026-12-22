**English** · [Deutsch](de/PRIVACY.md) · [Français](fr/PRIVACY.md)

# Privacy: guide for operators

This guide describes which personal data Skriptor processes, where it is stored, when the
application deletes it and what the operator must arrange themselves. It is aimed at operators and
their data protection officers and serves as the basis for the record of processing activities, the
privacy notice and the deletion and security policy.

> **Not legal advice.** Skriptor supports operators with data minimisation, storage limitation and
> data subject rights. Whether a specific installation is operated in compliance with data
> protection law depends on purpose, legal basis, contracts, configuration and organisation;
> responsibility for this remains with the operator. Where this guide names legal provisions, these
> are points to be checked, not assessments.

Version: this guide describes the code in the same commit. Settings and procedures in detail:
[OPERATIONS.md](OPERATIONS.md); security measures: [SECURITY.md](SECURITY.md); structure and data
model: [ARCHITECTURE.md](ARCHITECTURE.md).

## 1. Who is affected?

- **Users** with an account (local or via single sign-on): account data, sign-ins, jobs.
- **People in the recordings**: anyone who speaks or is named in a recording is affected by the
  transcription, even without an account. Skriptor does not know these people; their rights
  (access, erasure) can only be handled by the operator together with the person who uploaded the
  recording.
- **Third parties at sign-in**: anyone who types in someone else's e-mail address leaves their IP
  address and user agent in the audit log (the address itself only as a reference, see below).
- **Admins**: their actions are logged.

## 2. Data map

Periods in days; "mode `on`" means: retention is active (Administration → "Retention & deletion").
In preview mode (`dry_run`) and in mode `off`, the application deletes nothing based on the periods; explicit
deletions (account, job) run in every mode. The values in parentheses are the defaults from
`.env.example`.

| Category | Where | Purpose | Deletion | Setting |
|---|---|---|---|---|
| Account data: e-mail address, role, sign-in method, SSO identifier (issuer, subject), time of creation, last sign-in and activity, status (deactivated, approval, deletion), notification preference | PostgreSQL `users` | Sign-in, permissions, assignment of jobs | Account deletion (by an admin or by the user); in mode `on`, accounts without a sign-in after `inactive_account_days` (off), never admins or deactivated accounts | `RETENTION_INACTIVE_ACCOUNT_DAYS` |
| Password hash (Argon2id, local accounts only), 2FA secret (encrypted) | `users` | Authentication | with the account; an unconfirmed 2FA setup after 1 day (mode `on`) | – |
| Display name | `users` | local accounts only ("Administrator"); none is stored for SSO accounts | with the account | – |
| Source recordings (audio, video) | MinIO `uploads/<account>/<upload>/` | Transcription | Mode `on`: as soon as the job ends (default); without this setting, `media_max_days` (3) after the job was created. Never before the end of the job: a job that is still waiting or running by then keeps its recording until it ends (at most 7 days in the queue plus three times the hard task time limit; then the maintenance service ends it). Lifecycle rule as a safety net | `RETENTION_MEDIA_DELETE_ON_COMPLETION`, `RETENTION_MEDIA_MAX_DAYS` |
| Temporary copies of the recordings | API: volume `apicache` (proxy uploads only); worker: `/models/tmp` | Upload, processing | after the upload or the job; leftovers of an aborted process at the next start (API: older than 6 h, worker: older than the task time limit + 1 h) | – |
| Transcripts (text, timestamps, speaker labels `SPEAKER_00` …) | MinIO `transcripts/<account>/<job>/`, table `transcript_artifacts` | Result for the users | Mode `on`: `transcript_days` (30) after the end of the job; lifecycle rule 7 days later | `RETENTION_TRANSCRIPT_DAYS` |
| Job entries: file name of the recording, status, settings, detected language, error message, timestamps | `jobs` | Management, display | file name together with the transcripts; entry after `job_days` (30) or `failed_job_days` (7) from the end of the job (mode `on`) | `RETENTION_JOB_DAYS`, `RETENTION_FAILED_JOB_DAYS` |
| Audit log: event, time, account UUID, IP address (full or network only), user agent, request ID, details (e-mail addresses only as the reference `email_ref`) | `audit_events` | Security, traceability of admin and account actions | Mode `on`: entry after `audit_days` (90), IP/user agent/request ID after `audit_network_days` (30); on an account deletion, immediately stripped of IP, user agent, request ID and e-mail reference | `RETENTION_AUDIT_DAYS`, `RETENTION_AUDIT_NETWORK_DAYS`, `AUDIT_TRUNCATE_IP` |
| Retention run log | `retention_runs` | Evidence of the deletion runs | counts only, no personal data; 7 days or at least 90 days | – |
| Runtime settings | `runtime_settings` | Periods, pilot mode, links to the privacy notice and legal notice | permanent; contains only the UUID of the admin who made the last change | – |
| Erasure journal: UUIDs of deleted accounts and jobs, time | `erasure_journal`, file in the volume `erasurejournal`, copy `./backups/erasure-journal.jsonl` | Replaying the deletions after a backup has been restored | backup window + 7 days (21) | `BACKUP_KEEP`, `BACKUP_INTERVAL_SECONDS`, `ERASURE_JOURNAL_DAYS` |
| Sessions: account ID, sign-in method, CSRF secret, timestamps, with SSO the identity provider's tokens and the time of sign-in there | Redis | Sign-in | sign-out, 8 h without activity, 24 h at the latest; account deletion | – |
| Counters and markers: login limits per IP address (1 min, 1 h), account lockout under `lockout:<email_ref>` (15 min), hourly counters per account, used 2FA codes, upload markers (1 h), cancel flags, export tokens (60 s, only as a hash) | Redis | Protection against abuse, process flow | expire on their own; account deletion removes the account-related ones | – |
| Queue: job ID | Redis (Celery) | Processing | after processing; result entries after 1 h | – |
| Container logs of the API, worker and maintenance service: per request the method, route template, status and duration; audit lines without IP address and user agent; error messages. Caddy: per request the client IP only as a network (`/24` or `/48`), host, path without query (with account and job UUIDs), status, duration, no headers; error lines likewise. Logs of Keycloak, PostgreSQL and MinIO according to their own rules | Docker (`json-file`, 10 MB × 5 per service) | Operations, troubleshooting | rotated by size only, no period | `CADDY_LOG_IPV4_PREFIX`, `CADDY_LOG_IPV6_PREFIX` |
| Backups: app database (all tables above), bucket `transcripts`, with `BACKUP_KEYCLOAK_DB=true` the Keycloak database | `./backups/*.age` (profile `backup`, encrypted with age) | Recovery | of each kind the newest `BACKUP_KEEP` (14) files, one set per `BACKUP_INTERVAL_SECONDS` (1 day); if parts fail, additionally the `BACKUP_KEEP` newest complete sets | `BACKUP_KEEP`, `BACKUP_INTERVAL_SECONDS`, `BACKUP_KEYCLOAK_DB` |
| E-mails: recipient address, status, link; file name only with `NOTIFY_INCLUDE_FILENAME=true`; to admins only the number of pending approvals | SMTP relay, mailboxes | Completion e-mail, pilot mode | outside Skriptor | `SMTP_*`, `NOTIFY_*` |
| Browser: cookies (session, CSRF, SSO sign-in state for 10 min), `localStorage` (`skriptor.theme`, `skriptor.locale`) | User's device | Sign-in, chosen appearance and language | sign-out or expiry; settings until the user deletes them | – |
| Account at the identity provider | Keycloak database (`kcdata`) or external IdP | Single sign-on | outside Skriptor, even after an account deletion in Skriptor | – |
| Metrics | `/api/metrics` (internal network only) | Operations | counts only (accounts, jobs per status) | – |

What users see of this: the public page **"Retention periods"** (`/retention`, linked on the sign-in
page and in the footer) and the account page state the periods that are set; the job list and the
job page show the deletion date (only in mode `on`). The page reproduces the periods, not a legal
text.

## 3. Outbound connections

Skriptor processes recordings and transcripts on the operator's own server; no external
transcription service is used. The application itself opens the following connections: model
downloads in every installation (on the first use of a model), the others only if the respective
feature is set up. There is no egress allowlist: the API and worker are attached to the network
`public`, which has internet access ([SECURITY.md](SECURITY.md), "Infrastructure").

| Destination | When | What is transferred |
|---|---|---|
| Hugging Face Hub, for some alignment models `download.pytorch.org` | Worker, on the first use of a model (afterwards cached in the volume `modelcache`) | Model name, IP address of the server, for speaker recognition the `HF_TOKEN`; no recordings or texts |
| Identity provider (OIDC) | only with SSO (`OIDC_ENABLED=true`): the API at every SSO sign-in (tokens, keys); the browser at sign-in and sign-out | usual OIDC parameters; at sign-out, the ID token as `id_token_hint` in the browser |
| SMTP relay | optional, if `SMTP_HOST` and `SMTP_FROM` are set | see e-mails above |
| Have I Been Pwned (`api.pwnedpasswords.com`) | optional (`HIBP_CHECK_ENABLED=true`), for a new password | the first five characters of the SHA-1 hash |
| GitHub API (`api.github.com`) | optional (`UPDATE_CHECK=true`, default off): the API, when an admin opens the admin area, at most once a day (an hour after a failure) | IP address of the server and the repository asked about (`UPDATE_CHECK_REPO`); no user data, no version, nothing that identifies the installation |
| ACME certificate authority (e.g. Let's Encrypt) | Caddy, only if public certificates are set up instead of `tls internal` | Host names |

The telemetry of the ML libraries is switched off: both workers set
`PYANNOTE_METRICS_ENABLED=false`, `OTEL_SDK_DISABLED=true`, `HF_HUB_DISABLE_TELEMETRY=1` and
`DO_NOT_TRACK=1` (checked against the source code of the versions in use, see
[OPERATIONS.md](OPERATIONS.md), "Data minimisation"). They also set `USE_HUB_KERNELS=NO`, so that
transformers downloads no compiled kernels from Hugging Face Hub repositories on top of the models.
The browser loads content only from the server itself (CSP `default-src 'self'`, no external fonts,
no analytics tools). A custom `WHISPERX_DIARIZATION_MODEL` can contact other sources; the operator
checks this. The admin area links to the releases page on GitHub in every mode; the browser opens it
only when an admin follows the link ([OPERATIONS.md](OPERATIONS.md), "Version and update check").

## 4. Retention and automatic deletion

Admins set the periods at runtime (or via `.env` with `RETENTION_LOCKED=true`); the service
`maintenance` applies them hourly. What a run does, in which order and with which safeguards (never
data of unfinished jobs, objects before database entries, preview before the first deletion):
[OPERATIONS.md](OPERATIONS.md), "Retention & pilot mode" and "Maintenance service & deletion runs".
After an update to this version, an existing installation deletes data based on the periods only once
an admin has activated retention.

**Residual copies.** Even after a deletion in the application, data remains in these places until
the stated condition occurs. These periods belong in the deletion policy and, where necessary, in
the privacy notice:

- **Backups** (`./backups`, app database and transcripts, optionally the Keycloak database): until
  the last set from before the deletion is rotated out, usually after `BACKUP_KEEP` ×
  `BACKUP_INTERVAL_SECONDS` (14 days). If one part of the sets fails over several runs (for example
  MinIO), older complete sets are kept longer. The admin area shows the window and warns if it is
  longer than the audit log is kept. The operator keeps track of copies in other places (off-site)
  themselves. The profile does not back up source recordings (bucket `uploads`). During a run, an
  unencrypted copy of the transcripts is held in the memory of the backup container.
- **Unencrypted dumps outside `./backups`**, only if the operator takes them: before updates
  (`backups-pre-update/`, [OPERATIONS.md](OPERATIONS.md), "Updates & rollback") and of the database
  of the bundled Keycloak (`backups-keycloak/`, [RUNBOOKS.md](RUNBOOKS.md), "Recovery"): until the
  operator deletes them; there is no rotation. Do not keep pre-update dumps longer than the images
  of the version they come from.
- **After a restore**, deleted accounts and jobs are back. The erasure journal records what has been
  deleted since the dump, provided the dump is not older than the journal (backup window plus
  7 days; for an older set `restore-probe` warns); `make erasure-replay` deletes it again. This
  deliberately does not happen automatically ([OPERATIONS.md](OPERATIONS.md), "Backups").
  Conversely, the maintenance service removes the recordings and transcripts of jobs created after
  the dump as orphaned objects (if there are unusually many, only after the operator confirms). The
  time-based periods apply again as soon as the restored database is in mode `on`.
- **Container logs**: rotated by size only. The API, worker and maintenance service write neither
  IP addresses nor URL parameters, e-mail addresses or file names into them: SQL error messages
  without the query parameters, ffmpeg error output without the recording's metadata. Exception:
  for some database errors, PostgreSQL's own message already names the value concerned (for
  example a duplicate e-mail address in a uniqueness violation); if such an error ends up in the
  log, the value is in it. Lines from older versions remain until Docker rotates them out. Other
  services can log personal data, for example Keycloak (sign-in events) or PostgreSQL in error
  messages; their logs belong in the deletion policy.
- **Redis**: the persistence (AOF, snapshots in the volume `redisdata`) contains expired keys until
  the next rewrite; the maintenance service has the AOF rewritten daily.
- **PostgreSQL**: deleted or changed rows (for example removed IP addresses) remain as old row
  versions until the next `VACUUM` (autovacuum), and in the write-ahead log until its segments are
  recycled on disk.
- **Lifecycle rules** in MinIO are only a safety net in case the maintenance service fails; they
  delete a few days after the period. Outside mode `on` there are none.
- **Uploaded files after a deletion**: an upload URL remains valid for up to 1 h. If a browser
  still uploads after the deletion, the maintenance service removes the file as an orphaned object
  once it is older than 24 h.
- **Running job deleted**: if a job is deleted while the worker is processing it, the entry and the
  files in object storage are gone at once; the worker only receives the cancel signal and checks
  it between its steps. Until then (for long recordings, even hours) its copy of the recording stays
  in `/models/tmp` and the recording in memory; afterwards it deletes the copy and removes any
  transcripts it still uploads.
- **Outside Skriptor**: the account at the identity provider (a new SSO sign-in creates a new, empty
  account), mailboxes and logs of the SMTP relay, downloaded transcripts and exports on the users'
  devices, browser histories. Downloads carry `Cache-Control: no-store` so that transcripts do not
  remain in the browser cache.

On an account deletion, the audit log is pseudonymised, not anonymised: event type, time and the
account UUID remain until the audit-log period deletes them.

## 5. Data subject rights

| Right | What Skriptor provides | What the operator handles themselves |
|---|---|---|
| Access, data portability (Art. 15, 20 GDPR (German: DSGVO)) | "Export my data" on the account page: ZIP with account data, jobs, transcripts still stored (in the formats produced), the account's own audit entries with IP address and user agent, and the admin actions on the account, including admins' accesses to its transcripts (JSON). Admins can export for any account, including deactivated ones and those pending deletion ([OPERATIONS.md](OPERATIONS.md), "Access requests and data export") | Information on purposes, recipients and periods (privacy notice); data at the IdP, in the SMTP relay, in logs and backups; IP addresses of failed sign-ins (deliberately left out of the export because they may come from third parties; decide case by case); people in recordings without an account |
| Rectification (Art. 16) | SSO accounts take over the verified e-mail address from the IdP at every sign-in | E-mail address of local accounts (no UI; create the account again or change the database directly); contents of transcripts (users download them and correct them elsewhere) |
| Erasure (Art. 17) | "Delete account" on the account page and in the user management: account, jobs, recordings, transcripts, Redis counters; audit entries pseudonymised. Users can delete individual jobs at any time. Periods delete automatically | Account at the IdP; backups (restore with `make erasure-replay`); mailboxes; people in recordings without an account: delete the job in agreement with the person who uploaded it |
| Restriction of processing (Art. 18) | "Deactivate" blocks sign-in and protects the account from deletion for inactivity | There is no hold on individual jobs against the periods: back them up beforehand with an admin export or adjust the periods (applies to everyone) |
| Objection (Art. 21), withdrawal of consent | Each person can switch off e-mail notifications on the account page | organisational |

Anyone who cannot sign in (deactivated, pending deletion, waiting for approval in pilot mode)
contacts the admins; for these accounts, export and deletion are available in the user management.

## 6. Technical and organisational measures

Skriptor comes with these measures (details and limits in [SECURITY.md](SECURITY.md)):

- **System and data access**: Argon2id-hashed passwords, optional two-factor authentication, SSO
  via OIDC with PKCE, brute-force protection, server-side sessions, CSRF protection, roles
  `user`/`admin`. Each person sees only their own jobs; **admins can view all jobs and
  transcripts**. Every access to another person's transcript is logged (download, and the preview
  on the job page, which loads the transcript automatically; `foreign_artifact_accessed`, in the
  data export of the person concerned without the admin's name); the list and metadata of the jobs
  are not.
- **Separation and minimisation**: network segmentation (database, Redis, MinIO without internet
  access and without host ports), optionally a database role without DDL and superuser privileges
  for api, maintenance service and worker (`POSTGRES_APP_USER`), e-mail addresses in the audit log
  and in the account lockout only as a pseudonymous reference, optionally only the network of the
  IP address (`AUDIT_TRUNCATE_IP`), no display names of SSO accounts, no file names in e-mails
  (default), access logs without full IP addresses (Caddy: network only, API: none).
- **Encryption in transit**: TLS between browser and Caddy. Inside the Docker network, the services
  talk to each other unencrypted.
- **Deletion policy**: periods, preview, run log, two-phase account deletion, erasure journal for
  restores.
- **Logging**: audit log for sign-ins, account and admin actions, exports, deletions and deletion
  runs.

Not included and to be arranged by the operator:

- **Encryption at rest**: only the 2FA secret is encrypted in the database, and the sets in
  `./backups` are encrypted with age (except the copy of the erasure journal, UUIDs only). The
  database, MinIO, Redis and logs are stored unencrypted on the host; the operator sets up disk
  encryption (e.g. LUKS).
- **Access to the host**: anyone who can use Docker or root on the host can read all data
  (volumes, `./secrets`, `.env`). Keep this group small and log its access.
- **Backups**: the profile `backup` backs up the app database, transcripts and optionally the
  Keycloak database, encrypted with age, on the same host. It does not back up source recordings,
  Redis or `./secrets`; without `app_secret_key`, the 2FA secrets of a restored backup are
  unreadable. The operator arranges the safekeeping of the private age key (not on the server),
  storage outside the host and the retention of those copies.
- **Availability**: one host, no replication.
- **Updates**: keep images and dependencies up to date ([OPERATIONS.md](OPERATIONS.md),
  "Image pinning").
- **Admin accounts**: 2FA is not enforced; require it for admins by organisational means (with SSO,
  in the identity provider).

## 7. Checklist for operators

The following points are **to be checked** before going into production; the list is not
exhaustive.

1. **Clarify the role**: who is the controller? Is Skriptor operated for others (processing on
   behalf of a controller, Art. 28 GDPR)?
2. **Legal basis** for each purpose (Art. 6 GDPR), including for the people in the recordings. For
   recordings of conversations: consent or another legal basis for the people recorded; secretly
   recording privately spoken words can be a criminal offence (Section 201 StGB (German Criminal
   Code)).
3. **Special categories** (Art. 9 GDPR): recordings can contain health, trade union or other
   sensitive information; for speaker recognition see section 8.
4. **Information obligations** (Art. 13, 14 GDPR): write a privacy notice and link it under
   Administration → "Legal links" (sign-in page, footer, waiting page), the legal notice there
   too; `PRIVACY_URL` and `IMPRINT_URL` in `.env` are only the initial values, binding with
   `LEGAL_LINKS_LOCKED=true` ([OPERATIONS.md](OPERATIONS.md), "Privacy notice and legal notice").
   The data map and the page "Retention periods" provide the information on data and
   periods; the backup window and residual copies (section 4) are part of it.
5. **Record of processing activities** (Art. 30 GDPR): create it, using section 2 as the basis.
6. **Define the periods** and set them under Administration; after an update, check the preview
   and activate retention. Take into account statutory retention obligations in your own field
   (extend the periods instead of collecting data elsewhere).
7. **Contracts** (Art. 28 GDPR) with the hosting provider or data centre, SMTP provider, external
   identity provider and the storage location of off-site backups; for providers outside the EU,
   check the transfer (Chapter V GDPR). Fetching models from the Hugging Face Hub also
   transfers the server's IP address, as does the optional update check to GitHub
   (`UPDATE_CHECK=true`).
8. **Data protection impact assessment (DPIA)** (Art. 35 GDPR): check whether one is required, for
   example for large-scale processing of conversations, employee data or sensitive content.
9. **Employees**: the audit log, last activity and job data can allow conclusions about behaviour
   and performance. Check co-determination (Section 87(1) no. 6 BetrVG (German Works Constitution
   Act) or staff representation law) and employee data protection (Art. 88 GDPR, Section 26 BDSG
   (German Federal Data Protection Act)); regulate admins' access to transcripts.
10. **Access to end devices** (Section 25 TDDDG (German Telecommunications Digital Services Data
    Protection Act)): Skriptor sets cookies only for the session, CSRF protection and SSO sign-in,
    and stores appearance and language in `localStorage`; check whether these count as strictly
    necessary.
11. **Roles and permissions**: who is an admin (sees all transcripts), who has access to the
    host, the backups and `./secrets`? Require 2FA for admins.
12. **Personal data breaches** (Art. 33, 34 GDPR): define the reporting channel and
    responsibilities; the audit log and `make audit-ref` help with the investigation.
13. **Data subject requests**: define the procedure for access, erasure and rectification
    (section 5), including for people without an account.
14. **Backups and restore**: define and rehearse the retention of the sets, storage outside the
    host, safekeeping of the private age key and the restore procedure (`make restore-probe`,
    `make erasure-export`, `make erasure-replay`).
15. **Pilot mode and roles at the IdP**: who may sign in? `PILOT_MODE` and
    `OIDC_REQUIRED_ROLES` restrict the group ([OPERATIONS.md](OPERATIONS.md)).

## 8. Speaker recognition

The optional speaker recognition (pyannote) separates the voices within a recording. In the
process, voice features (embeddings) are created in the worker's memory; only the speaker labels
(`SPEAKER_00`, `SPEAKER_01`, …) on the text segments are stored, no embeddings, and there is no
matching against known people across recordings. Whether and when this is processing of
biometric data within the meaning of Art. 9 GDPR needs to be checked. The feature can be switched
off per job and is only available if a Hugging Face token is configured (`HF_TOKEN` or
`secrets/hf_token` with `DIARIZATION_ENABLED=true`).

## 9. What Skriptor does not do

- Skriptor does not generate a privacy notice or any other legal texts and does not obtain
  consent; it links to the operator's texts.
- No encryption at rest except for the 2FA secret and the backups; no backup of the source
  recordings or of Redis, and a backup of the Keycloak database only with
  `BACKUP_KEYCLOAK_DB=true`.
- No anonymisation: the audit log is pseudonymised on an account deletion.
- No deletion at the identity provider, in mailboxes or in container logs.
- No automatic replay of deletions after a restore (deliberately; see section 4).
- No hold on individual accounts or jobs against the periods (Art. 18) and no UI for changing the
  e-mail address of local accounts.
- No egress allowlist for the API and worker.
- No guarantee of legal compliance and no certification.
