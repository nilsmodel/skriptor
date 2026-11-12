# Changelog

All notable changes to Skriptor are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project aims to follow [Semantic Versioning](https://semver.org/).

## [0.1.0] — 2026-07-26

Initial public release of **Skriptor** (formerly "WhisperX WebUI"), a
self-hosted, multi-user transcription and speaker-diarization web app.

### Added

**Transcription**
- WhisperX pipeline (faster-whisper ASR → word-level alignment → optional
  pyannote diarization → writers) served through a warm Celery worker.
- Output formats: SRT, VTT, TXT, TSV, JSON.
- Audio and video ingest (mp3, wav, m4a, flac, ogg, opus, mp4, mov, mkv, webm,
  …) with ffmpeg audio extraction and `ffprobe` content validation.
- Presigned direct-to-object-storage uploads (up to 5 GB) plus a storage-proxy
  mode that routes uploads/downloads through the API for single-origin
  deployments.
- Cooperative job cancel, progress/stage reporting, idempotency keys, soft/hard
  timeouts, VRAM cleanup between jobs, and a poison-pill redelivery guard.

**Authentication & authorization**
- Dual auth: local Argon2id accounts **and** Keycloak OIDC SSO, sharing one
  opaque server-side session (BFF pattern) and RBAC model.
- OIDC Authorization Code flow with PKCE (S256), confidential client, JWKS
  validation, browser-bound state, server-side token refresh, RP-initiated
  logout; identity keyed on `(iss, sub)` with no e-mail auto-linking.
- Roles (user/admin), tenant isolation (users see only their own jobs), admin
  user management with last-admin / self-lockout protection.
- First-run admin bootstrap without a hard-coded password; forced password
  change on first login.
- Optional TOTP 2FA for local accounts (secret encrypted at rest).

**Security**
- Signed double-submit CSRF tokens + Origin allowlist on mutating requests;
  pinned CORS; HSTS/CSP and related security headers at the edge and in the app.
- Per-IP login rate limiting, per-account lockout, generic error/timing to
  resist user enumeration; NIST-aligned password policy with optional HIBP
  k-anonymity screening.
- Network segmentation (public/data planes), non-root read-only containers,
  `cap_drop: ALL`, `no-new-privileges`, Docker secrets, hardened Redis and
  scram-sha-256 Postgres.
- Structured audit log for auth, lockout, password/role/2FA and job events.

**Frontend**
- React + Vite + TypeScript SPA (Login, Dashboard, JobDetail, Account, Admin,
  ChangePassword) with a German-first, bilingual UI (German/English language
  switcher; strings in `frontend/src/i18n/{de,en}.yaml`).
- Light / dark / auto theme switcher, persisted per browser (`localStorage`);
  *auto* follows the OS `prefers-color-scheme`.
- White-label branding via `BRAND_*` environment variables, exposed at
  `/api/branding` (name, org, logos, accent colours, default locale).

**Operations**
- Docker Compose stack with `cpu`, `gpu`, `keycloak`, `observability` and
  `backup` profiles; Caddy reverse proxy with automatic TLS.
- CPU worker (Apple Silicon, `int8`) and CUDA worker for the NVIDIA DGX Spark
  (Blackwell) via `Dockerfile.gpu` (NGC CUDA 13 + CTranslate2 built from source as Hopper PTX, JIT-forwarded to Blackwell).
- Multihost and subpath deployment modes (single origin behind an external
  Caddy, e.g. `your-host.example/whisperx/`).
- Alembic migrations gated by a one-shot migrate service; PostgreSQL backup
  sidecar; Prometheus metrics (internal only).
- Optional SMTP e-mail notifications to the job owner on completion
  (`SMTP_*`, `NOTIFY_MIN_SECONDS`).
- MinIO and `mc` images pinned by digest.

### Verified on hardware

The GPU path was brought up end-to-end on an **NVIDIA DGX Spark (GB10 Blackwell,
aarch64, CUDA 13)** behind an existing reverse proxy at `<host>/whisperx/`:
`torch.cuda` reports *NVIDIA GB10*, `ctranslate2.get_cuda_device_count()` is `1`,
and a **30-minute MP3 transcribes with diarization in ~2.5 minutes (~12× realtime)**
using `large-v3`. Fixes that came out of that bring-up:

- `Dockerfile.gpu`: build CTranslate2 with `CUDA_ARCH_LIST=9.0+PTX` — CTranslate2's
  legacy `FindCUDA` path ignores `CMAKE_CUDA_ARCHITECTURES` and cannot express
  two-digit archs, and its autodetect list contains `compute_53`, which CUDA 13
  rejects. The shipped `compute_90` PTX is JIT-forwarded to `sm_121`.
- `Dockerfile.gpu`: install `ffmpeg`, drop NGC's `torchao` (breaks
  `transformers.Pipeline`, and with it diarization), pin `torchaudio==2.9.1` to
  match the NGC torch-2.9 ABI (NGC ships none), and add `omegaconf` explicitly
  because `whisperx` must be installed `--no-deps`. A build-time smoke test now
  imports the whole stack so such breakage fails the build, not the first job.
- `frontend/.dockerignore`, `backend/.dockerignore`: keep a host `node_modules`
  out of the image (it shadowed the container install and broke `vite build`).
- `gen-secrets.sh`: secret **files** are `0644` (directory stays `0700`) — on
  native Linux the non-root containers otherwise cannot read bind-mounted secrets.
- Subpath fixes: `redir` targets must be full URLs (a leading-slash argument is
  parsed as a path matcher), the SPA's raw logout redirect now honours the router
  base path, `KC_HOSTNAME` must include the sub-path or Keycloak emits `/resources`
  links that 404, and the outer proxy must forward `Host:` (see the outer-proxy
  contract in [docs/OPERATIONS.md](docs/OPERATIONS.md)).

### Security reviews

Two multi-agent adversarial security reviews (find → independent verification)
were run before release: round 1 confirmed and fixed 12 findings; round 2 (after
the subpath / storage-proxy / OIDC-state work) confirmed and fixed 6 more. See
[docs/SECURITY.md](docs/SECURITY.md).

[0.1.0]: https://github.com/nilsmodel/skriptor/releases/tag/v0.1.0
