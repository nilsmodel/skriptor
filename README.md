**English** · [Deutsch](docs/de/README.md) · [Français](docs/fr/README.md)

# Skriptor

**Self-hosted, multi-user WhisperX transcription and speaker diarization — a secure web app with local accounts and Keycloak SSO.**

Skriptor turns audio and video into accurate, word-level, speaker-labelled
transcripts (SRT · VTT · TXT · TSV · JSON) through a clean web UI. It wraps the
[WhisperX](https://github.com/m-bain/whisperX) pipeline (faster-whisper +
alignment + [pyannote](https://github.com/pyannote/pyannote-audio) diarization)
in a hardened FastAPI backend-for-frontend, a React single-page app, and a
Docker Compose stack you can run on your own hardware.

Runs locally on macOS (Apple Silicon, CPU) for development and in production on
an **NVIDIA DGX Spark** (GB10 Grace-Blackwell) or any CUDA GPU host — the same
Compose stack, switched by a profile.

[![CI](https://github.com/nilsmodel/skriptor/actions/workflows/ci.yml/badge.svg)](https://github.com/nilsmodel/skriptor/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
![Python 3.13](https://img.shields.io/badge/python-3.13-blue)
![React 18](https://img.shields.io/badge/react-18-61dafb)
[![NVIDIA Blackwell / DGX Spark ready](https://img.shields.io/badge/NVIDIA-Blackwell%20%2F%20DGX%20Spark%20ready-76B900?logo=nvidia&logoColor=white)](docs/GPU.md)

---

## What is Skriptor?

Skriptor is a **self-hosted transcription service** for teams. Users upload
recordings through the browser; a GPU/CPU worker transcribes them with WhisperX,
aligns words to timestamps, optionally identifies who spoke when, and stores the
results for download. It is designed to be run inside your own infrastructure so
that sensitive audio never leaves your control.

Key characteristics:

- **Multi-user with tenant isolation** — every user sees only their own jobs;
  admins see everything and manage users.
- **Two authentication modes side by side** — local Argon2id accounts **and**
  Keycloak OIDC single sign-on, sharing one server-side session and RBAC model
  (a backend-for-frontend / BFF pattern; the browser holds an opaque session
  cookie and a CSRF cookie, OIDC access and refresh tokens stay server-side).
- **Security-first** — CSRF protection, rate-limiting, account lockout, optional
  TOTP 2FA, strict security headers, network segmentation, Docker secrets,
  non-root app containers, and `cap_drop: ALL` plus a read-only root filesystem
  for every service but Keycloak. See [docs/SECURITY.md](docs/SECURITY.md).
- **One stack, two compute profiles** — the same Compose project runs a CPU
  worker for development and a CUDA worker for the DGX Spark.
- **Privacy-friendly defaults** — configurable retention periods with a preview of what a run would delete,
  source recordings deleted when their job ends, self-service data export and
  account deletion, and a privacy guide for operators. See
  [Privacy](#privacy) below.

## Features

- 🎙️ **Transcription** with WhisperX (faster-whisper) and word-accurate
  **alignment**.
- 👥 **Speaker diarization** via pyannote (requires a HuggingFace token).
- 🎬 **Broad format support**: audio (mp3, wav, m4a, flac, ogg, opus, …) and
  video (mp4, mov, mkv, webm, …) — the audio track is extracted with ffmpeg.
- 📤 **Direct large-file uploads** (presigned, up to 5 GB) straight to object
  storage; a proxy mode routes uploads through the API for single-origin
  deployments.
- 📄 **Output formats**: SRT, VTT, TXT, TSV, JSON.
- 🔐 **Dual auth**: local Argon2id accounts **and** Keycloak OIDC (PKCE,
  confidential client, opaque server sessions).
- 🛡️ **RBAC** (user/admin), CSRF protection, per-IP rate limiting, per-account
  lockout, optional **TOTP 2FA**, and a structured audit log.
- 👤 **Multi-user** with tenant isolation and admin user management.
- 🚦 **Optional pilot mode**: new SSO accounts wait for an admin's approval and
  see only a waiting page until then; admins approve or reject them in the user
  management (approval also with `make approve`). `OIDC_REQUIRED_ROLES`
  optionally admits only SSO accounts with a given role.
- 🌗 **Light / dark / auto theme** toggle (persisted) and **trilingual UI**
  (German/English/French) with a language switcher; all UI strings live in YAML
  language files.
- 🎨 **White-label branding** via `BRAND_*` env (name, org, logos, accent colours),
  served to the SPA at `/api/branding` — rebrand without recompiling.
- ✉️ **Optional e-mail notifications** — the worker mails the job owner when a
  longer transcription finishes (configured via `SMTP_*`): status and link
  only by default, to verified addresses, with a per-user opt-out.
- 🖥️ **NVIDIA DGX Spark / Blackwell ready** — a dedicated CUDA worker image
  (`Dockerfile.gpu`, CTranslate2 built from source as Hopper PTX (`9.0+PTX`), JIT-forwarded to Blackwell `sm_121`); see
  [docs/GPU.md](docs/GPU.md).
- 🐳 **Docker Compose** with CPU/GPU profiles, automatic TLS (Caddy), network
  segmentation, and Docker secrets.

Architecture, auth design and security controls are documented in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and
[docs/SECURITY.md](docs/SECURITY.md).

> **Languages:** this README and the in-depth guides under [`docs/`](docs/)
> (architecture, security, operations, runbooks, privacy, GPU) are in English, with
> German versions in [`docs/de/`](docs/de/) and French versions in
> [`docs/fr/`](docs/fr/) (switcher at the top of each page).
> [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md) are in English only.

## Screenshots

| Dashboard — upload & job list | Job detail — speaker-labelled transcript |
|---|---|
| ![Skriptor dashboard](docs/img/dashboard.png) | ![Skriptor job detail with transcript](docs/img/job-detail.png) |

| Admin — user management | Dashboard (dark theme) |
|---|---|
| ![Skriptor admin user management](docs/img/admin.png) | ![Skriptor dashboard, dark theme](docs/img/dashboard-dark.png) |

| Sign in (light · German) | Sign in (dark · French) |
|---|---|
| ![Skriptor login, light theme](docs/img/login.png) | ![Skriptor login, dark theme](docs/img/login-dark.png) |

The UI is trilingual (German/English/French) with a theme switcher
(light/dark/auto) and white-label branding — the neutral placeholder logo above is
replaced via `BRAND_*`.

The SPA lives in `frontend/` (pages: Login, Dashboard, JobDetail, Account,
Admin, ChangePassword) and ships with neutral branding out of the box.

## Quick start (local, macOS / CPU)

Prerequisite: **Docker Desktop**.

```bash
make secrets       # generate strong local secrets into ./secrets/ (also run by `make up`)
make up            # create .env from .env.example, build & start the stack
make trust-ca      # (macOS, once) trust Caddy's dev root CA so *.localhost has no TLS warning
```

Then open **https://app.localhost** in your browser.

- **Local admin**: e-mail `admin@example.com` (from `.env`), password in
  `secrets/bootstrap_admin_password` (you're forced to change it on first login).
- **Try SSO**: click "Log in with Keycloak SSO" → dev users `sso-admin` (Skriptor
  admin) or `sso-user`, password in `secrets/keycloak_demo_password` (generated by
  `make secrets`, imported on Keycloak's first start; older dev volumes keep their
  previous passwords until `make clean`).

> `*.localhost` (app/auth/s3) resolve to `127.0.0.1` automatically in all common
> browsers. Without `make trust-ca` you'll see certificate warnings from Caddy's
> dev CA.

Handy commands:

```bash
make logs S=worker                    # tail one service's logs
make ps                               # service status
make create-admin EMAIL=you@example.com   # add another local admin
make down                             # stop (data kept)
make clean                            # stop + delete volumes (DATA LOSS)
```

### Enable speaker diarization

Diarization needs a pyannote model from HuggingFace:

1. Create a HuggingFace account and accept the model conditions once
   (`pyannote/speaker-diarization-*` and its segmentation model).
2. Create a read token and hand it to the workers, in one of two ways:
   - In `.env` (`HF_TOKEN=hf_…`), then run `docker compose up -d` (recreates the
     API, which enables the checkbox, and the worker, which uses the token). The
     token reaches the workers as an environment variable (visible via
     `docker inspect`); keep `.env` private (`chmod 600 .env`).
   - As a Docker secret: leave `HF_TOKEN` in `.env` empty, write the token to
     `secrets/hf_token` (`printf '%s' 'hf_…' > secrets/hf_token`, the file
     `make secrets` created), set `DIARIZATION_ENABLED=true` in `.env` and run
     `docker compose up -d --force-recreate api worker` (`gpu` profile:
     `api worker-gpu`).

   Either way the API never receives the token, only the switch
   `DIARIZATION_ENABLED`.
3. The "Speaker recognition" checkbox becomes active in the UI (with optional
   min/max speaker counts).

## Architecture

FastAPI is the only (confidential) OIDC client; the browser holds just an opaque
session cookie (plus a CSRF cookie). Uploads go directly to object storage via
presigned URLs (or through the API in proxy mode); a warm Celery worker runs the
WhisperX pipeline. API and workers are attached to both networks (outbound access
for model downloads, the IdP and SMTP); only Caddy publishes host ports.

```mermaid
graph TB
  Browser["Browser (React SPA)"]
  subgraph public["Network: public (egress; only Caddy publishes ports)"]
    Caddy["Caddy 2 · TLS · security headers · upload cap"]
  end
  subgraph data["Network: data (internal:true, no host ports)"]
    API["FastAPI · BFF · auth · job API"]
    Worker["Celery worker (c=1) · warm WhisperX"]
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
```

Full write-up, data model and pipeline stages:
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Configuration

Configuration lives in `.env` (copy from `.env.example`). Secrets are generated
into `./secrets/` by `make secrets` and mounted as Docker secrets. The optional
`HF_TOKEN` and `SMTP_PASSWORD` go either into `.env` (keep it private,
`chmod 600 .env`) or into `secrets/hf_token` and `secrets/smtp_password`
(created empty). A non-empty value in `.env` wins; an empty one counts as unset,
so the secret file applies. The token reaches only the workers, the SMTP
password the workers and the API (approval mails in pilot mode). Nothing
sensitive is baked into images.

### Branding (white-label)

Skriptor is white-label. Branding is env-driven and exposed to the SPA at
**`/api/branding`**:

| Variable | Purpose | Default |
|---|---|---|
| `BRAND_NAME` | Product name | `Skriptor` |
| `BRAND_ORG` / `BRAND_ORG_SHORT` | Operating organization (optional) | _(empty)_ / `Skriptor` |
| `BRAND_ORG_URL` | Organization link | _(empty)_ |
| `BRAND_LOGO_LIGHT` / `BRAND_LOGO_DARK` | Logo assets in `frontend/public/` | `logo.svg` / `logo-dark.svg` |
| `BRAND_PRIMARY` / `BRAND_PRIMARY_DARK` | Accent colours (light / dark theme) | `#2563eb` / `#5b7cfa` |
| `BRAND_SUPPORT_EMAIL` | Support contact | _(empty)_ |
| `DEFAULT_LOCALE` | UI language for visitors without a language of their own (`de` \| `en` \| `fr`; case and region are ignored, any other value means `de`) | `de` |
| `PRIVACY_URL` / `IMPRINT_URL` | Initial values of the links to the operator's privacy notice and imprint on the login page and in the footer, which admins change under Administration → "Legal links" (absolute http(s) URL or a path on this host) | _(empty)_ |
| `LEGAL_LINKS_LOCKED` | `true` keeps `PRIVACY_URL` / `IMPRINT_URL` authoritative; the admin area then only shows the links | `false` |

The accent colours fill the main buttons, whose text is white (`#fff`) in the
light theme and near-black (`#0d0f13`) in the dark theme. For that text to stay
readable (WCAG 1.4.3, 4.5:1), `BRAND_PRIMARY` needs a contrast of at least
**4.5:1 against `#fff`** and `BRAND_PRIMARY_DARK` at least **4.5:1 against
`#0d0f13`**. Links use the same colours on the page and the cards, so leave some
margin: the defaults reach 5.17:1 and 5.21:1.

To rebrand: set the `BRAND_*` variables, drop your own logo files (light + dark)
into `frontend/public/`, and rebuild the frontend (`docker compose build frontend`).
The bundled SPA ships with neutral branding. The UI is fully **trilingual
(German/English/French)** with an in-app language switcher. A visitor sees the
language they picked in the switcher (saved in the browser), else their browser's
language if the UI offers it, else `DEFAULT_LOCALE` (`de`/`en`/`fr`); the default is
not saved, so a new value reaches every visitor without a choice of their own. UI
strings live in `frontend/src/i18n/{de,en,fr}.yaml` — another language needs its own
file, registered in `LOCALES` in `frontend/src/i18n/index.tsx`, and its code in
`UI_LOCALES` in `backend/app/config.py`.

### Key `.env` settings

| Setting | Meaning |
|---|---|
| `COMPOSE_PROFILES` | Which services run — pick `cpu` **or** `gpu`, optionally add `keycloak`, `observability`, `backup`. |
| `ENVIRONMENT` | `dev` \| `prod` (prod hides API docs, JSON logs, and refuses to start with placeholder/weak secrets, the dev OIDC client secret or `COOKIE_SECURE=false`). |
| `CADDYFILE` | `Caddyfile` (default, multihost: three `*.localhost` hosts, presigned direct-to-MinIO) or `Caddyfile.subpath` (single origin behind an external proxy; also set `BASE_PATH`/`BASE_SEG`/`VITE_BASE_PATH` and `STORAGE_PROXY_MODE=true`, see `.env.subpath.example`). |
| `CADDY_BIND_ADDRESS` | Host IP for Caddy's published ports; unset = all interfaces. Use `127.0.0.1` behind an outer proxy (Docker-published ports bypass ufw). |
| `HSTS_VALUE` | `Strict-Transport-Security` value sent by Caddy; default `max-age=31536000` (this host only). `includeSubDomains` / `preload` are opt-in (docs/OPERATIONS.md, "TLS / domains"). |
| `IMAGE_TAG` | Tag of the self-built `skriptor/*` images; unset = the release version. A new tag per update keeps the previous images for a rollback without rebuild. |
| `WHISPERX_DEFAULT_MODEL` / `WHISPERX_ALLOWED_MODELS` | Whisper model selection (`tiny`…`large-v3`). |
| `WHISPERX_COMPUTE_TYPE` | `int8` (CPU) / `float16` (GPU). |
| `HF_TOKEN` | HuggingFace token — enables diarization (alternatively `secrets/hf_token`). |
| `DIARIZATION_ENABLED` | Offers diarization in the UI. Follows `HF_TOKEN`; set `true` when the token is in `secrets/hf_token`. |
| `MAX_UPLOAD_SIZE` / `MAX_UPLOAD_BYTES` / `MAX_AUDIO_SECONDS` | Upload and duration caps (keep the byte/human values in sync). |
| `OIDC_*` | Keycloak issuer, client, admin-role mapping, optional required role (`OIDC_REQUIRED_ROLES`). |
| `PILOT_MODE` | Initial value of the pilot-mode switch in the admin area (new SSO accounts wait for approval). |
| `UPDATE_CHECK` / `UPDATE_CHECK_REPO` | Off by default. `true`: the admin area also says whether a newer release exists; when an admin opens it, the API asks `api.github.com` for the tags of `UPDATE_CHECK_REPO` (`owner/name`, default `nilsmodel/skriptor`), at most once a day (an hour after a failure; a restart starts afresh). GitHub sees the server's IP address and the repository asked about, and the User-Agent `Skriptor-update-check` names the software; no user data, no version, nothing that identifies the installation (docs/PRIVACY.md, section 3). Version, build and the releases link are shown either way (docs/OPERATIONS.md, "Version and update check"). |
| `SMTP_*` / `NOTIFY_MIN_SECONDS` / `NOTIFY_INCLUDE_FILENAME` | Optional completion e-mails (active once `SMTP_HOST` + `SMTP_FROM` are set; the filename only with `NOTIFY_INCLUDE_FILENAME=true`). |
| `AUDIT_TRUNCATE_IP` | Store only the network of client IPs in the audit log (default: full address, removed after the retention period). |
| `RETENTION_*` | Seed values of the retention periods admins change at runtime (`RETENTION_LOCKED=true` keeps the `.env` values authoritative). |
| `BACKUP_*` | Profile `backup`: encrypted backups of the databases and transcripts; `BACKUP_AGE_RECIPIENTS` (age public key) is required, `BACKUP_KEEP` files of each kind are kept, one set every `BACKUP_INTERVAL_SECONDS`. See [docs/OPERATIONS.md](docs/OPERATIONS.md#backups). |
| `ERASURE_JOURNAL_DAYS` | The erasure journal remembers deletions for the backup window plus 7 days; set it higher when backups are kept longer elsewhere. |

See `.env.example` for the complete, commented list.

## Deployment

- **Local / multihost (default):** three `*.localhost` hostnames, Caddy internal
  TLS, presigned direct-to-MinIO uploads — this is what `make up` gives you.
- **DGX Spark subpath (production test):** Skriptor runs under a path
  (`your-host.example/whisperx/`) behind an **existing** Caddy that also serves other
  services, in single-origin mode: `STORAGE_PROXY_MODE=true`
  (uploads/downloads via the API so MinIO needs no route of its own),
  `CADDYFILE=Caddyfile.subpath`, and this stack's Caddy published on high ports
  bound to loopback (`CADDY_BIND_ADDRESS=127.0.0.1`).
- **GPU (DGX Spark / Blackwell):** the GPU worker uses `Dockerfile.gpu` (NGC
  CUDA 13 base + CTranslate2 built from source, because there is no official
  aarch64 CUDA wheel). See [docs/GPU.md](docs/GPU.md).
- **Production Keycloak, real TLS domains, backups, image pinning, updates and
  rollback, hardening:**
  see [docs/OPERATIONS.md](docs/OPERATIONS.md).
- **Runbooks** (draining the worker, rotating secrets, restoring, operating
  limits): see [docs/RUNBOOKS.md](docs/RUNBOOKS.md).

## Security highlights

- BFF pattern: OIDC access and refresh tokens live **only** server-side; the
  browser holds an opaque session cookie (`__Host-sid`; `wx_sid`, scoped to
  `BASE_PATH`, in subpath mode). The ID token reaches the browser only once, as
  `id_token_hint` in the logout URL.
- Argon2id password hashing; NIST-aligned password policy; optional HIBP
  k-anonymity screening.
- Keycloak OIDC with Authorization Code + PKCE (S256), confidential client,
  identity keyed on `(iss, sub)` with no e-mail auto-linking.
- Signed double-submit CSRF tokens + Origin allowlist on every mutating request
  of a session (the local login runs before one exists).
- Presigned uploads (or API proxy uploads in subpath mode) with hard size caps at
  the edge, a server-side re-check and a byte cap in the worker; `ffprobe`
  validation plus a bounded decode that enforces the duration cap even when
  metadata is missing (extension/MIME never trusted).
- Network segmentation; non-root app containers; every service with
  `no-new-privileges` and `cap_drop: ALL` (images that start as root get back
  only what their entrypoint needs) and, except Keycloak, a read-only root
  filesystem; Docker secrets (`HF_TOKEN` and `SMTP_PASSWORD` may come from
  `.env` instead and then reach only the services that use them); audit log of
  login, account, 2FA and job events.

Details, known limitations and the adversarial-review history:
[docs/SECURITY.md](docs/SECURITY.md).

## Privacy

Skriptor helps operators with data minimisation, storage limitation and
data-subject rights; legal responsibility stays with the operator. What the code
does today:

- **Self-hosted processing.** Recordings and transcripts are processed and
  stored on your own infrastructure; no external transcription service is used.
  With the default configuration Skriptor itself connects out for model
  downloads (Hugging Face Hub; some alignment models from `download.pytorch.org`),
  and optionally to the identity provider (SSO), the e-mail relay, the
  breached-password check, GitHub for the update check (off by default) and
  for ACME certificates. There is no egress allow-list.
- **No tracking.** No analytics, no third-party fonts or CDNs (CSP
  `default-src 'self'`); cookies only for the session, CSRF protection and SSO
  sign-in; theme and language are kept in the browser's `localStorage`.
  Telemetry of the ML libraries (pyannote metrics, OpenTelemetry, Hugging Face
  Hub) is switched off in both workers.
- **Tenant isolation.** Each user sees only their own transcriptions;
  administrators can view and manage all of them.
- **Configurable retention.** Administrators set in the browser when
  recordings, transcripts, job records and audit entries are deleted. The admin
  area shows what the next run would delete and asks before deletion is switched
  on or a period is shortened there (periods fixed in `.env` with
  `RETENTION_LOCKED=true` take effect on restart); an upgraded installation
  deletes nothing by period until an admin activates retention.
- **Recordings deleted on completion.** With retention active (the setting
  `.env.example` uses for new installations), the source recording is deleted
  as soon as its job ends.
- **Visible deletion dates.** With retention active, users see when their
  transcripts are deleted; a public page (also before sign-in) lists the
  configured periods.
- **Self-service export and deletion.** Users download their data as JSON
  together with their transcripts and delete their account with all jobs and
  files.
- **Minimal logs.** IP addresses in the audit log are removed after a
  configurable period (with retention active), e-mail addresses are stored
  there only as a pseudonymous reference, and the API writes no access log
  with IP addresses or URLs. Completion e-mails carry no file names by default and can be
  switched off per user.
- **Speaker labels only.** Diarization stores speaker labels (`SPEAKER_00` …),
  no speaker embeddings.
- **Backups and restores.** Backups are encrypted with age to the operator's
  public key, the backup window is configurable (`BACKUP_KEEP`), and an erasure
  journal lets the operator delete again, after a restore, what the backup
  brought back.
- **Transparency links.** Administrators link the operator's own privacy
  notice and imprint in the admin area (initially from `PRIVACY_URL` and
  `IMPRINT_URL`); Skriptor writes no legal text.

Not claimed: compliance or certification, encryption at rest (only TOTP secrets
and backups are encrypted), anonymisation (deleted accounts' audit entries are
pseudonymised), or deletion beyond Skriptor itself (backups until they rotate,
the identity provider, mailboxes, container logs). The operator guide
[docs/PRIVACY.md](docs/PRIVACY.md) has the data map, the
residual copies, the technical and organisational measures and a checklist of
operator duties; it is not legal advice.

## Testing

CI (`.github/workflows/ci.yml`) runs these jobs on every push to `main`, on every PR and weekly:

- **locks** — the hashed locks (`backend/requirements.lock`, `backend/requirements-dev.lock`
  with the dev tools, the CI tool locks in `ci/`, the GPU lock's hashes) checked against
  their sources and PyPI, before the jobs that install from them start.
- **backend** — `ruff check` + `ruff format --check` + `pytest` (line and branch coverage, at least 98 %) on exactly the locked versions: unit tests for the
  security-critical pure logic plus integration tests against real PostgreSQL 17 +
  Redis 7 via testcontainers (locally this needs Docker) — login/lockout, CSRF,
  RBAC, tenant isolation, admin guards and the jobs API.
- **frontend** — `npm run typecheck` (tsc) + `npm run test:coverage` (Vitest, at least 95 % of lines and of branches, e.g. the de/en
  i18n parity spec) + `npm run build` (Vite production build).
- **compose** — `docker compose config` across all profiles, a check that every
  third-party image is digest-pinned, `caddy validate` for both Caddyfiles, and
  `scripts/test-kc-admin-block.sh` (Keycloak admin block in both Caddyfiles), and that the
  CTranslate2 tag the GPU image builds from still points to the audited commit.
- **audit** — `pip-audit` on `backend/requirements.lock` and
  `backend/requirements-gpu.lock` + `npm audit --audit-level=moderate` (the whole
  frontend tree, dev dependencies included). For the GPU lock, pip-audit accepts only the
  unreachable advisories that [docs/SECURITY.md](docs/SECURITY.md) lists under "Known
  limitations", each only while the lock pins the affected version.
- **images** — builds the api, CPU worker, frontend, backup and MinIO images (no
  push) and scans them with Trivy (HIGH/CRITICAL with an available fix; the worker
  is report-only), and also the PostgreSQL image at the digest docker-compose.yml
  pins (report-only, nothing built). The GPU image is not built in CI ([docs/GPU.md](docs/GPU.md)); its
  lock's hashes are checked against PyPI in the locks job.
- **sast** — static analysis, every unsuppressed finding fails: Bandit (Python, every check
  at every severity), Semgrep (registry rulesets for Python, React/TypeScript, Dockerfiles,
  Compose and GitHub Actions, tests included) and zizmor (the workflows, offline). See
  [docs/SECURITY.md](docs/SECURITY.md) and CONTRIBUTING.md for local runs.
- **secrets** — gitleaks over the full git history.

### End-to-end smoke test

`scripts/e2e_smoke.py` drives a **running** stack with headless Chrome and checks the
whole path a user takes: the SPA loads under its base path, branding/theme/language
work, local login succeeds, an upload becomes a job, the worker produces a transcript,
the artifact downloads, the admin page loads, and logout returns to the login page
*under the base path*.

```bash
pip install playwright && playwright install chromium
python3 scripts/e2e_smoke.py                            # reads ./.env + ./secrets/
python3 scripts/e2e_smoke.py --audio interview.mp3      # real speech -> asserts transcript
python3 scripts/e2e_smoke.py --set-password 'S3cret…'   # fresh install: clears the forced change
```

By default it is a **closed** test: Chromium is launched with `--host-resolver-rules`
so `APP_HOSTNAME` resolves straight to this stack's own Caddy port, sending the correct
Host header and TLS SNI while bypassing any edge proxy. That separates "is Skriptor
healthy?" from "is the edge proxy configured right?" — two faults that look identical in
a browser. Pass `--base-url https://host/path/` to test through the edge instead.
Screenshots of every step land in `e2e-artifacts/`; the exit code is non-zero if any
check fails.

See [CONTRIBUTING.md](CONTRIBUTING.md) for local dev, style, and PR conventions.

## Credits

Skriptor builds on WhisperX, faster-whisper, CTranslate2, pyannote.audio,
PyTorch, FastAPI, React and many other open-source projects, and runs alongside
PostgreSQL, Redis, MinIO, Caddy and Keycloak. Full attribution with license
identifiers — and an explanation of why Skriptor is Apache-2.0 despite depending
on AGPL-3.0 MinIO and source-available Redis — is in [CREDITS.md](CREDITS.md).

## License

Skriptor is licensed under the **Apache License 2.0** — see [LICENSE](LICENSE)
and [NOTICE](NOTICE). Copyright 2026 Skriptor contributors.
