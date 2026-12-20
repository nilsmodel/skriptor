**English** · [Deutsch](de/ARCHITECTURE.md) · [Français](fr/ARCHITECTURE.md)

# Architecture

**Skriptor** is a self-hosted, multi-user web interface for WhisperX transcription with
speaker recognition. This document describes the stack, the data flow and the data model.
Auth design and security controls: see [SECURITY.md](SECURITY.md).

## Stack

| Layer | Choice | Rationale |
|---|---|---|
| API (BFF) | FastAPI (Python 3.13) | Async, DI auth guards, mature OIDC/JWT support |
| Worker | Celery, prefork `--concurrency=1` | GPU compute-bound; model stays warm, 1:1 on the GPU |
| Frontend | React + Vite + TypeScript (SPA) | static build, "dumb" client in the BFF pattern |
| Database | PostgreSQL 17 | JSONB for job params, Alembic migrations |
| Queue/cache/sessions | Redis 7 | Broker + opaque sessions + rate limit + cancel flags |
| Object storage | MinIO (S3) | presigned direct uploads; lifecycle rules as a safety net for retention |
| Maintenance | `python -m app.maintenance` (API image) | Retention runs, pending account deletions, stuck jobs, orphaned objects, erasure journal |
| Reverse proxy/TLS | Caddy 2 | automatic HTTPS + security headers |
| IdP | Keycloak 26 | OIDC (bundled in dev / external in prod) |

## Services & data flow

```mermaid
graph TB
  Browser["Browser (React SPA)"]
  subgraph public["Network: public (egress; only Caddy publishes ports)"]
    Caddy["Caddy 2 · TLS · security headers · upload cap"]
  end
  subgraph data["Network: data (internal:true, no host ports)"]
    API["FastAPI · BFF · auth · job API"]
    Worker["Celery worker (c=1) · warm WhisperX"]
    Maint["Maintenance · retention"]
    PG[("PostgreSQL 17")]
    Redis[("Redis 7")]
    MinIO[("MinIO")]
    KC["Keycloak 26 (dev)"]
  end
  Browser -->|"HTTPS: SPA + /api/*"| Caddy
  Browser -->|"presigned PUT/GET"| Caddy
  Caddy --> API & KC & MinIO
  API --> Redis & PG & MinIO
  API -->|"OIDC (code/JWKS)"| KC
  Worker -->|"consume"| Redis
  Worker -->|"audio/results"| MinIO
  Worker -->|"status/progress"| PG
  Maint --> PG & Redis & MinIO
```

API and worker are attached to both networks (outbound access for model downloads, the IdP, SMTP
and the optional update check of the API, off by default); only Caddy publishes host ports. The maintenance service (`maintenance`) is attached only to
the `data` network.

**Retention:** By default, the maintenance service performs a run every hour
(`app/privacy/retention.py`):
end stuck jobs, complete pending account deletions, apply the time-based periods
(only in mode `on`), remove objects without an account or job, and reconcile the buckets'
lifecycle rules. A Postgres advisory lock keeps runs of the service and of the CLI apart. Details:
[OPERATIONS.md](OPERATIONS.md), "Maintenance service & deletion runs".

**Erasure journal:** Every deletion of an account or job is recorded as a UUID in `erasure_journal`
(same transaction). The maintenance service mirrors the entries into a file on its volume
`erasurejournal` (outside `pgdata`); the backup service copies it next to the backups. After a
dump has been restored, `python -m app.manage erasure-journal replay` deletes again whatever the
dump brought back (`app/privacy/journal.py`; OPERATIONS.md, "Backups"). Which data is stored where
and when it is deleted: [PRIVACY.md](PRIVACY.md).

**Transcription flow:** Browser fetches a presigned PUT from the API → uploads the file directly to
MinIO → API validates the size (HEAD) and enqueues the job → worker fetches the audio, validates it
(ffprobe), transcribes (warm), aligns, optionally diarizes, writes artifacts to MinIO, updates the
status in Postgres → browser polls `GET /api/jobs/{id}` and downloads results via presigned GET
(or through the API in storage proxy mode). Optionally, the worker e-mails the job owner on
completion (SMTP, see below).

## Pipeline (WhisperX)

1. **ASR** — `whisperx.load_model` (cached warm) + `transcribe(batch_size, language?)`
2. **Alignment** — `load_align_model` + `align` (word timestamps; unsupported languages are skipped)
3. **Diarization** (optional) — `whisperx.diarize.DiarizationPipeline` + `assign_word_speakers` (HF token)
4. **Writer** — `whisperx.utils.get_writer` → SRT/VTT/TXT/TSV/JSON → MinIO

Progress/cancel are reported between the stages (polling; cooperative cancel flag in Redis).

## Data model (core)

- **users**: id, email (unique), email_verified, display_name (local accounts only, e.g.
  "Administrator"; no display name is stored for SSO accounts), identity_provider
  (`local`/`keycloak`), external_issuer/subject
  (unique), app_role, password_hash (Argon2id, local only), totp_* (totp_setup_at: start of a
  2FA setup that has not yet been confirmed), must_change_password, disabled,
  last_login_at, last_activity_at (last sign-in, local or SSO), deletion_requested_at
  (account is being deleted: no sign-in, cannot be reactivated) and deletion_requested_by
  (`admin`/`self`/`retention`/`restore`), notify_on_completion,
  approval_status (`pending`/`approved`/`rejected`, pilot mode: `app/auth/approval.py`; an
  account awaiting approval sees only `/auth/me` and the SPA's waiting page).
- **jobs**: id, user_id, original_filename (goes with the transcripts), status, params (JSONB),
  input_key (an upload belongs to exactly one job), output_keys, progress, stage,
  detected_language, error, idempotency_key (unique per user), timestamps, media_purged_at,
  artifacts_purged_at.
- **transcript_artifacts**: job_id, kind, object_key, bytes.
- **audit_events**: ts, actor_user_id, event_type, source_ip, user_agent, correlation_id, detail
  (e-mail addresses only as the reference `email_ref`, `app/security/pseudonym.py`).
- **runtime_settings**: exactly one row with the settings that can be changed at runtime
  (retention periods and mode, the "preview pending" marker, pilot mode, the links to the
  operator's privacy notice and legal notice); rules in `app/privacy/policy.py`, access via
  `app/runtime_settings.py`.
- **retention_runs**: history of the retention runs (numbers only, no personal data);
  the admin area and API for it: `app/admin/retention_routes.py`,
  `frontend/src/components/RetentionSettings.tsx`. `GET /api/privacy/policy`
  (`app/privacy/routes.py`) publicly returns the effective periods; jobs and `GET /api/auth/me`
  carry the deletion dates calculated from them.
- **erasure_journal**: deleted accounts (`user`) and jobs (`job`) as a UUID with a timestamp and
  `mirrored_at` (written to the journal file); unique per kind and UUID. Not part of the
  audit log; entries expire after the backup window plus 7 days.

Data subject rights: data export (`app/privacy/export.py`, ZIP generated while it is sent) and
self-deletion (`app/privacy/account_routes.py`, `/api/account`; admin export in
`app/admin/routes.py`); the deletion itself is handled by `app/privacy/erasure.py`.

## Auth design

See [SECURITY.md](SECURITY.md). In essence: FastAPI is the only (confidential) OIDC client; the
browser holds an opaque session cookie and a CSRF cookie. OIDC access and refresh tokens stay
server-side; the ID token reaches the browser only at logout, as `id_token_hint`. Local accounts
(Argon2id) and Keycloak accounts share the same session/RBAC mechanism.

## Frontend, branding & i18n

- The SPA (React + Vite) is a static build; at start-up it fetches its auth configuration
  (`GET /api/auth/config`) and the white-label brand (`GET /api/branding`).
- **Branding** is env-driven (`BRAND_*`) and is served server-side via `/api/branding`
  (name, organisation, logos, accent colours, `default_locale`, plus the links
  `privacy_url`/`imprint_url` from the runtime settings, which admins set in the admin area;
  initially, and while `LEGAL_LINKS_LOCKED=true`, from `PRIVACY_URL`/`IMPRINT_URL`, which also stand
  in when the database cannot be read). Rebranding without a backend rebuild; logo assets live in
  `frontend/public/`. After a change of the links, the admin card has the SPA fetch the branding
  again. → `app/meta.py`, `frontend/src/branding.tsx`
- **Transparency**: the sign-in page, waiting page and footer link to the operator's privacy notice
  and legal notice (if set) and to the public page `/retention` with the configured periods
  (`GET /api/privacy/policy`, without sign-in).
  → `frontend/src/components/LegalLinks.tsx`, `components/LegalLinksSettings.tsx` (admin card),
  `pages/RetentionInfo.tsx`, `components/RetentionCard.tsx`
- **Dark mode**: switchable (Light / Dark / Automatic) with persistence in `localStorage`;
  "Automatic" follows `prefers-color-scheme`. Each theme has its own accent colour, and there is a
  separate dark logo asset. → `frontend/src/theme.tsx`, `components/Controls.tsx`
- **i18n**: trilingual (German/English/French) with a language switcher; all UI strings live
  in YAML language files (`frontend/src/i18n/{de,en,fr}.yaml`), which a small YAML loader in
  `frontend/vite.config.ts` (js-yaml) turns into plain objects at build time. A
  chosen language is saved in the browser; otherwise the browser language applies if the UI offers
  it, else `DEFAULT_LOCALE`. → `frontend/src/i18n/`

## Notifications (optional)

If `SMTP_HOST` + `SMTP_FROM` are set (`notifications_enabled`), the worker e-mails the job owner
as soon as a transcription finishes that ran longer than `NOTIFY_MIN_SECONDS`. Sending is
best-effort (an error is logged but never affects the job result). → `app/notifications.py`

## One stack, two compute profiles

CPU (Apple Silicon, `int8`) and GPU (DGX Spark, CUDA `float16`) via the Compose profiles `cpu`/`gpu`.
The GPU worker uses its own image (`Dockerfile.gpu`, NGC CUDA 13 + CTranslate2 source build),
see [GPU.md](GPU.md).
