# Changelog

All notable changes to Skriptor are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project aims to follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Upgrading from 0.4.2

No migration of the app database and no new service, volume, secret or
setting: the usual update (docs/OPERATIONS.md, "Updates & rollback")
rebuilds the images and recreates the containers on their volumes.

- With the `keycloak` profile, dump `keycloak-db` before the update, as
  the update block in docs/OPERATIONS.md does (`$D-kc.dump`). On its first
  start Keycloak 26.8.4 records its version in the database; with
  PostgreSQL no table structure changes. Keycloak does not support running
  an older version on that database: the way back to 0.4.2 needs the dump
  ("Updates & rollback", step 3). An `up` without `--build` keeps the old
  Keycloak image (docs/OPERATIONS.md, "Image pinning").
- `postgres` and `keycloak-db` are recreated, as the pinned digest
  changes. PostgreSQL stays 17.12, and on every platform but riscv64 the
  image is the same as before.
- The api and the CPU worker get the new base lock (see Changed); the CPU
  worker then installs ffmpeg, torch and the `[worker]` packages anew,
  whose dependencies are resolved at build time without hashes
  (docs/SECURITY.md, "Supply chain"). The GPU worker runs its base install
  from `pyproject.toml` again and then the steps after it;
  `requirements-gpu.lock` is unchanged and only the CTranslate2 build
  stays cached. After the update, a job's worker log should show
  `align_done` (docs/GPU.md).

### Security

- Bundled Keycloak 26.8.3 → 26.8.4 (`keycloak/Dockerfile`, image
  `26.8.4-2` of 2026-12-23). It fixes 15 more advisories in Keycloak
  itself; the three for Undertow in its release notes do not concern the
  image, which does not contain Undertow. The rebuild also brings RHEL's
  fixes for glibc (RHSA-2026:115930) and sqlite-libs (RHSA-2026:120656)
  and newer nss and nspr packages; the third-party libraries keep their
  versions. No build option, Compose setting or realm setting changes.
  Checked on 2026-12-31 with a local copy of the stack's Keycloak and its
  database: 26.8.4 starts on the database of 26.8.3, both demo users sign
  in through the authorization code flow with the same claims and roles as
  before, a session begun before the update stays valid, and restoring the
  dump brings 26.8.3 back.
- docs/SECURITY.md lists ten CVEs in Netty 4.1.140.Final that Keycloak
  tracks in open issues; 26.8.3 has them as well, and no Keycloak release
  has a newer Netty yet.
- CI job `sast`: Semgrep still pins wcmatch 8.x, which now also has
  GHSA-5fhc-4v76-7q52 (medium, only in the CI); docs/SECURITY.md gives the
  reason why it stays open.

### Changed

- Backend: fastapi 0.168.1 → 0.168.3, starlette 1.10.0 → 1.11.2 and
  python-multipart 0.0.34 → 0.0.37 (`make lock`; no other pin of the base
  lock moves). Starlette now always decodes form fields as UTF-8 and no
  longer matches a route when the path ends in a line break.
- Frontend: react-router-dom 7.18.7 → 7.18.8; js-yaml 5.6.0 → 5.6.1 in the
  dev tools.
- PostgreSQL: the digest of `postgres:17.12-alpine` of 2026-12-17 for
  `postgres`, `keycloak-db`, `skriptor/backup` and the backend tests; it
  differs from the previous one only in its riscv64 image.
- Development and CI: ruff 0.17.7 → 0.17.8, Semgrep 1.189.0 → 1.190.0 and
  actions/upload-pages-artifact 5.0.0 → 5.0.1.

### Fixed

- `make lock-gpu` kept the old release's hashes when a pin's version in
  `backend/requirements-gpu.lock` was edited in place, and still exited 0:
  uv takes a pin's hashes from the existing output file when the version
  there is the same, and the target compiled the lock onto itself. Local
  tests and pip-audit passed; only the CI step "GPU lock hashes published
  on PyPI" noticed, and otherwise the GPU image build would have failed at
  `--require-hashes` on the GPU host. The urllib3 update in 0.4.1 and the
  transformers update in 0.4.2 had to delete the entry's hash lines by
  hand first. The target now gives uv a copy of the lock with only its
  pins, under the same name in a temporary directory, so every hash comes
  from PyPI, and copies the result back only if uv succeeds. The committed
  lock comes out byte for byte the same (checked with uv 0.13.10, the CI's
  version). The help text, CONTRIBUTING.md and docs/GPU.md now say that
  the target hashes every pin afresh. New tests run the target and that CI
  step with a stand-in for uv that reuses hashes as uv does; no test can
  tell offline which release a hash belongs to, so the CI step remains the
  check against PyPI. No pin and no image change.

## [0.4.2] — 2026-12-22

### Upgrading from 0.4.1

No database migration and no new service, volume, secret or setting: the
usual update (docs/OPERATIONS.md, "Updates & rollback") rebuilds the
images and recreates the containers on their volumes. Going back to 0.4.1
needs no restore.

- Both workers get `USE_HUB_KERNELS=NO` from `docker-compose.yml`, and
  the worker code sets it as a default too (see Security); it is not a
  setting in `.env`.
- The api and the CPU worker install their base lock again, as
  `pyproject.toml` changes (with the same versions). The CPU worker then
  installs ffmpeg, torch and the `[worker]` packages anew, now with
  transformers 5.25.1 and `kernels` 0.19.1; the dependencies of
  `[worker]` are resolved at build time without hashes, so newer releases
  of them can come in (docs/SECURITY.md, "Supply chain"). The other
  Debian packages of both images stay as the cached upgrade layer has
  them (docs/OPERATIONS.md, "Security updates on rebuild").
- The GPU worker runs its base install from `pyproject.toml` again: its
  pinned packages stay, but their unpinned dependencies are resolved
  anew. It then reinstalls its ML layer from `requirements-gpu.lock`
  (transformers, `kernels`, `tomlkit`, see Security) and repeats the
  steps after it; only the CTranslate2 build stays cached. After the
  update, a job in a language other than en, fr, de, es and it should
  show `align_done` in the worker log (docs/GPU.md).

### Security

- CI tools in `ci/` (jobs `audit` and `sast`): urllib3 2.8.0 → 2.8.1, the
  move that 0.4.1 left for after the CI's 7-day cutoff
  (`make lock-ci UV_ARGS="--upgrade-package urllib3"`; no other pin
  moves). Every lock in the repository now pins urllib3 2.8.1. No image
  and no server changes: the tools run in CI and, for a local SAST run,
  in a contributor's own environment (CONTRIBUTING.md), which gets 2.8.1
  the next time it is installed from the lock.
- CI job `audit`: pip-audit over `backend/requirements-gpu.lock` now
  accepts one advisory that no path in Skriptor reaches, only while the
  lock pins the affected version: a guard fails the step once that pin
  moves, and a test checks guard, pin and docs together.
  GHSA-rr9w-vmjp-9cg9 (CVE-2026-137940, medium): Pillow 13.0.0 crashes
  in `ImageMath`, which nothing in the workers calls; no release has a
  fix yet. Since 2026-12-22 it failed the job, together with
  GHSA-p9cj-vqc4-6qf6 of transformers 5.24.1, which the next entry
  closes, and the job then skipped `npm audit`; the GPU-lock scan and
  `npm audit` now run even if a scan before them failed. Closed by
  Pillow 13.0.0 → 13.1.0 once it is released and 7 days old, which needs
  a check on the Spark and a release, and removes the exception. The CPU
  worker has the same version; docs/SECURITY.md, "Known limitations",
  has the details.
- Both workers: transformers 5.24.1 → 5.25.1 (`[worker]` in
  `backend/pyproject.toml`, `backend/requirements-gpu.lock`). It closes
  GHSA-p9cj-vqc4-6qf6 (CVE-2026-145808, high, fixed in 5.25.0): the
  optional HTTP server `transformers serve` let a client load any model;
  nothing in Skriptor starts it. From 5.25 on, transformers declares
  `kernels` as a dependency, and `from_pretrained` raises without it
  unless Hub kernels are switched off. As the GPU image installs its lock
  with `--no-deps`, a worker started without that switch would then have
  skipped the word alignment, with only a warning, for every language
  aligned through a Hugging Face Wav2Vec2 model (all but en, fr, de, es
  and it); so the GPU lock gains `kernels` 0.19.1 and its dependency
  `tomlkit` 0.15.3, and `[worker]` pins `kernels` too, so that the CPU
  worker installs the same version. With Hub kernels on, transformers may
  download compiled kernels from Hugging Face Hub repositories
  (`kernels-community/*`) and run them in the worker, unhashed: both
  workers therefore set `USE_HUB_KERNELS=NO`, in `docker-compose.yml` and
  as a default in `app/transcription` (an explicit value wins), so that
  models run on transformers' own torch code as before
  (docs/OPERATIONS.md, "Worker telemetry"). Dependabot ignores `kernels`
  like the other worker pins. All three releases are past the 7-day
  cooldown.
  Checked on a DGX Spark on 2026-12-22: the GPU worker image built with
  this code differs from 0.4.1's only in these three packages, and it
  transcribed a 58-second English and a 55-second Dutch test dialogue of
  two voices (the Dutch one aligned through a Hugging Face model), with
  transcription (`large-v3`, batch size 16), alignment and diarization all
  on the GPU. For both, the worker logged `align_done`, all words got
  timestamps (157 and 159), and the two speakers were told apart correctly
  in the dialogue's 8 turns.

## [0.4.1] — 2026-12-22

### Upgrading from 0.4.0

No database migration and no new service, volume, secret or setting: the
usual update (docs/OPERATIONS.md, "Updates & rollback") rebuilds the
images and recreates the containers on their volumes. Going back to 0.4.0
needs no restore.

- The api and the CPU worker get the new backend locks (uvloop, see
  Changed). The CPU worker installs ffmpeg, torch and the `[worker]`
  packages anew, as those layers come after the locks; the dependencies of
  `[worker]` are resolved at build time without hashes, so newer releases of
  them can come in (docs/SECURITY.md, "Supply chain"). The other Debian
  packages of both images stay as the cached upgrade layer has them
  (docs/OPERATIONS.md, "Security updates on rebuild").
- The GPU worker runs its base install from `pyproject.toml` again, as
  the release changes the version there: its pinned packages stay, but
  their unpinned dependencies (uvloop among them) are resolved anew. It
  then reinstalls its ML layer from `requirements-gpu.lock` (urllib3, see
  Security) and repeats the steps after it, among them the NLTK data,
  torchaudio and ffmpeg; only the CTranslate2 build stays cached. After
  the update, a job's worker log should show `align_done` (docs/GPU.md).

### Security

- GPU worker: urllib3 2.8.0 → 2.8.1 (`backend/requirements-gpu.lock`; no
  other pin moves), the version the api and the CPU worker have had since
  0.4.0. It closes the four advisories urllib3 published on 2026-12-15. Two
  of them are high and reachable, as the worker reads the audio from MinIO
  through urllib3: GHSA-3964-798m-7ccq (CVE-2026-141414: a negative chunk
  size made it buffer a streamed response without limit) and
  GHSA-8qhf-47q9-4g2j (CVE-2026-141413: a gzip response with several
  members could repeat its data until memory ran out); only MinIO itself,
  or whoever can alter the plain-HTTP traffic to it inside the Compose
  network, could send such a response. The other two need what the worker
  does not have: a proxy for GHSA-rhw4-jf8v-p749 (CVE-2026-141412, high:
  proxy headers leaked through a tunnel on low-level redirects) and
  brotlicffi for GHSA-c576-wqhc-7pm8 (CVE-2026-141415, medium: streaming a
  chunked Brotli response could loop forever). 2.8.1 is adopted 6 days
  after its release, inside the 7-day cooldown, as the maintainer's
  decision, because of the two reachable advisories. The CI tools in `ci/`
  (jobs `audit` and `sast`) keep urllib3 2.8.0 in this release; they move
  to 2.8.1 in a separate change once the CI's 7-day cutoff admits it (from
  2026-12-22, 07:00Z), which needs no release.
  Checked on a DGX Spark on 2026-12-21, before the update: the GPU
  worker image built with this lock (it differs from 0.4.0's image only
  in urllib3) transcribed a 58-second English test dialogue of two voices
  on the GPU through the pipeline call a job makes, with `large-v3`, batch
  size 16, alignment and diarization. The worker logged `align_done` (not
  `align_skipped`), all 157 words got timestamps, the two speakers came
  out in the dialogue's 8 turns, and the app's MinIO client answered
  through urllib3 2.8.1. docs/GPU.md and docs/SECURITY.md now say so
  instead of "alignment not confirmed yet".

### Changed

- Backend: uvloop 0.23.0 → 0.24.0, the event loop that uvicorn runs the
  api on (both locks; no other pin moves). It bundles libuv 1.53.0
  instead of 1.52.1, and a connection opened with
  `create_connection(sock=...)` or `create_unix_connection(sock=...)`
  that is closed before it is set up no longer closes the socket's file
  descriptor a second time, which could close an unrelated connection
  that had reused the number; the api's database, Redis and HTTP clients
  connect by host and port and do not take that path. Because libuv 1.53
  starts subprocesses with `posix_spawn` on Linux too, uvloop now forks
  when `preexec_fn` or `pass_fds` is given, and a `preexec_fn` that drops
  privileges fails there (MagicStack/uvloop#799, still open); the api
  starts no subprocess on its event loop. 0.24.0 also drops Python 3.8.
  It closes no advisory. The workers and the maintenance service have it
  installed too but run no event loop. The GPU worker does not install
  the lock: it gets uvloop unpinned through `uvicorn[standard]` in its
  base install from `pyproject.toml`, which the lock change does not
  touch; a build of 0.4.1 resolves that install anew (see Upgrading from
  0.4.0) and so also takes the newest uvloop.

### Fixed

- The CI job `compose` failed now and then in
  `scripts/test-kc-admin-block.sh` with exit code 255 and no other output;
  a re-run of the same commit passed. The script took the pinned Caddy
  image from `docker compose config --images | grep -m1 …` under
  `pipefail`. `grep` quits at the first match, and when Compose wrote its
  next line after that, it died of SIGPIPE, which the docker CLI reports
  as exit 255. This script and `scripts/test-s3-minio-block.sh` now hand
  Compose's whole output to `grep` as a here-string, as
  `scripts/test-caddy-log-redaction.sh` already did, so Compose has
  finished writing before `grep` reads; the Caddy and Prometheus steps of
  the job, which Actions runs without `pipefail`, use the same form. An
  image without a digest pin still fails the step. No application code
  changed.

## [0.4.0] — 2026-12-21

### Upgrading from 0.3.0

One migration of the app database, `0008`, which the `migrate` service
applies on the update (first bullet), and no new service, volume or secret;
the new settings `UPDATE_CHECK`, `UPDATE_CHECK_REPO` and `LEGAL_LINKS_LOCKED`
are optional and leave the new update check off and the legal links editable
in the admin area (see Added). The usual update (docs/OPERATIONS.md,
"Updates & rollback") rebuilds the images and recreates the containers on
their volumes.
PostgreSQL stays 17.12 and the MinIO server keeps its version: their data
is not migrated, and going back to the previous images needs no restore.
The bundled Keycloak (profile `keycloak`) moves from 26.8.2 to 26.8.3 and
migrates its realm data on the first start (second bullet).

- Migration `0008` adds the links to the privacy notice and legal notice to
  the runtime settings and copies the current `PRIVACY_URL` and
  `IMPRINT_URL` into them, so the installation links the same pages after the
  update. From then on admins change them under Administration → "Legal
  links", and editing the two variables in `.env` has no effect, unless
  `LEGAL_LINKS_LOCKED=true` (see Added). 0.3.0 still runs on the migrated
  schema, but its `migrate` service does not know revision `0008` and stops
  the stack: before going back to 0.3.0, stop `api`, `maintenance` and the
  worker and run `docker compose run --rm migrate alembic downgrade 0007`
  with the **new** image (docs/OPERATIONS.md, "Updates & rollback", step
  2). The downgrade drops the links set in the admin area, and 0.3.0 links
  what `PRIVACY_URL` and `IMPRINT_URL` say: copy changed links into `.env`
  first.
- With the `keycloak` profile, dump `keycloak-db` before the update, as
  the update block in docs/OPERATIONS.md does (`$D-kc.dump`). On its
  first start Keycloak 26.8.3 migrates the data of every realm
  (`MigrateTo26_8_3` records the size of existing AES keys; no new tables
  or columns), and Keycloak does not support going back to 26.8.2 on the
  migrated database: the way back to 0.3.0 needs that dump
  ("Updates & rollback", step 3). Outside the update block:

  ```bash
  docker compose exec -T keycloak-db \
    pg_dump -U keycloak -d keycloak -F c > kc-$(date +%F).dump
  docker compose up -d --build keycloak
  ```

  An `up` without `--build` keeps the old Keycloak image
  (docs/OPERATIONS.md, "Image pinning").
- Every self-built image changes, and the update rebuilds them all: the api
  and the CPU worker get the new backend locks, the GPU worker the new
  versions in `pyproject.toml` (its `requirements-gpu.lock` is unchanged, so
  it keeps urllib3 2.8.0, with two reachable high advisories, until that
  lock is updated after a check on the GPU; see Security), the frontend is
  built with Node.js 22.24.0 and the new npm lock, and the new base images
  of `skriptor/frontend`, `skriptor/minio` (Alpine 3.25.1) and
  `skriptor/backup` (the PostgreSQL rebuild of 2026-12-16) renew their
  upgrade layers by themselves. `postgres` and `keycloak-db` are recreated
  from the same PostgreSQL image. The CPU worker installs ffmpeg anew, as
  the backend's locks changed, and so gets 7:7.1.6 with the fix of the
  critical CVE-2026-135736 (DSA-6684-1). The other Debian packages of the
  api and CPU worker images stay as their cached upgrade layer has them: a
  new `OS_UPGRADE_CACHE_BUST` in `.env` renews it (docs/OPERATIONS.md,
  "Security updates on rebuild").
- On arm64 hosts the renewed Alpine layers still get busybox 1.38.0-r9
  (and, in `skriptor/backup`, krb5 1.22.4): Alpine has not updated its
  aarch64 package index for 3.25 since 2026-12-15 (as of 2026-12-19).
  Once it has, a new `OS_UPGRADE_CACHE_BUST` brings in the fixes
  (docs/SECURITY.md, "Backup image").
- With the `backup` profile, switch `BACKUP_AGE_RECIPIENTS` to a
  post-quantum key: the backup image's age 1.4.0 warns about classic
  X25519 keys (see Security, PostgreSQL image; docs/OPERATIONS.md,
  "Backups").

### Security

- CI job `images`: Trivy now also scans the PostgreSQL image that the
  services `postgres` and `keycloak-db` run, at the digest
  docker-compose.yml pins (read from there, so the scan cannot drift from
  the deployment). Nothing is built for it, and the scan only reports, as
  the CPU worker's does: its findings close only with a new upstream
  digest. Redis, Caddy, Prometheus and Keycloak are still not scanned
  (docs/SECURITY.md, "Third-party images from Compose").
- CI: actions/setup-node 7.1.0 → 7.2.0 (pinned by commit SHA). Its bundled
  undici 6.29.1 closes GHSA-2m5v-pch6-74hx (a custom `checkServerIdentity`
  in `Agent`'s `tls` option was dropped; setup-node passes none); the
  release also fixes resolving Node versions and GitHub API rate limits.
- CI job `sast`: Semgrep 1.187.0 → 1.189.0. 1.188.0 brings OpenTelemetry
  1.37.0 → 1.45.3 (GHSA-xcq7-p3pf-p88h, GHSA-mf5v-w3w3-f6cg: ReDoS in the
  trace-context header parsers; Semgrep parses only a `traceparent` it
  builds itself when tracing is on, which the CI does not use) and no
  longer needs ruamel.yaml.clib. 1.189.0's Python parser reads template
  strings (PEP 750) and `except` lists without parentheses (PEP 758); its
  other changes concern C#, Python 3.15, `semgrep test` and Supply Chain
  scans, none of which the job uses, and it moves pywin32 311 → 312,
  which is installed on Windows only. Semgrep still pins mcp 1.29.0 and
  wcmatch 8.x; the reasons for those alerts stay in the security notes.
- Prometheus 3.13.5 → 3.13.7 (LTS line, profile `observability`). It
  fixes Go `net/http` (GO-2026-6859), golang.org/x/net (GO-2026-6860,
  GO-2026-6866), OpenTelemetry (GO-2026-6974, GO-2026-6975),
  klauspost/compress (GO-2026-6865), grpc (GO-2026-6443) and an open
  redirect in the web UI (`/graph`), plus PromQL, TSDB and remote-write
  bugs. 3.13.6 brought these fixes, but only as
  `v3.13.6-distroless`, whose index labels every platform `linux/amd64`,
  so arm64 hosts cannot pull it. 3.13.7 fixes the image publishing and
  is a plain tag again, built like 3.13.5: BusyBox, user `nobody`, the
  TSDB in the image's volume `/prometheus`. Existing installations have
  nothing to do: the volume keeps its owner, and the usual update
  (docs/OPERATIONS.md, "Updates & rollback") recreates the container
  with the metrics collected so far. Still open, as docs/SECURITY.md
  lists: the fixes of Go 1.26.12, which no 3.13 release is built with
  yet, and go-openapi/swag GHSA-hwp8-w8pv-xq8f.
- Bundled Keycloak 26.8.2 → 26.8.3 (image `26.8.3-0`, profile `keycloak`;
  0.3.0 has `26.8.2-3`). 26.8.3 fixes 23 Keycloak advisories, among them
  account takeover after a login through an IdP (CVE-2026-127227, critical;
  the supplied realm has no IdP), memory exhaustion without authentication
  through the PAR endpoint (CVE-2026-112206; Caddy passes it on), an
  identity swap in the WebAuthn passwordless login (CVE-2026-114461),
  impersonation of administrators of other realms (CVE-2026-133431) and
  client registration with revoked tokens (CVE-2026-133434). It updates
  Guava to 33.7.2-jre (GHSA-xxph-c9ww-hj94), jackson-databind to 2.21.8
  (CVE-2026-110879), the PostgreSQL JDBC driver to 42.7.14 (CVE-2026-107314,
  CVE-2026-107315), ASM to 9.11.1 (CVE-2026-110257, CVE-2026-110258,
  CVE-2026-110260, CVE-2026-110261, CVE-2026-110263), Vert.x to 4.5.36
  (CVE-2026-118489) and the MariaDB driver to 3.5.11 (GHSA-fhx5-2xqw-2cgm,
  GHSA-h599-m3w5-9m7x, GHSA-grfq-r75j-rw9x, GHSA-4jq2-8v3c-97w8,
  GHSA-wfxr-v78w-p49r), which Keycloak does not use here, as `keycloak-db`
  is PostgreSQL. The image is built after the rebuilds 26.8.2-4 and
  26.8.2-5, so it also has their sqlite-libs 3.34.1-12.el9_9
  (RHSA-2026:104830: CVE-2026-119373, CVE-2026-119379, CVE-2026-119586) and
  glibc 2.34-290.el9_9.2 (RHSA-2026:110819: CVE-2026-136270). The first
  start migrates the realm data: dump `keycloak-db` before the update
  (Upgrading from 0.3.0). Still open, as docs/SECURITY.md lists: RHEL 9
  packages that Red Hat has not fixed yet, among them pcre2 (three high
  findings), and OpenTelemetry API 1.62.0 (GHSA-ccrj-gw8r-854m).
- PostgreSQL image `postgres:17.12-alpine` (services `postgres` and
  `keycloak-db`, the backup image's base, the test container) →
  upstream's rebuild of 2026-12-16 (`sha256:af0fdbc8…`) on Alpine 3.25.1.
  It brings the OpenSSL fixes up to 3.5.10 (among them CVE-2026-107494
  and CVE-2026-124709), busybox CVE-2026-140044, the libxml2 fixes up
  to 2.13.9-r5 and krb5 1.22.4 (CVE-2026-131917, CVE-2026-131918,
  CVE-2026-137717, CVE-2026-138338, CVE-2026-144713, CVE-2026-144714,
  CVE-2026-144716). PostgreSQL stays 17.12, so the data needs no migration:
  the usual update (docs/OPERATIONS.md, "Updates & rollback") recreates
  the containers on their volumes and rebuilds the backup image. That
  image now installs age 1.4.0 from Alpine 3.25 instead of 1.3.2: it
  warns in the log about every file encrypted to a classic X25519 key,
  later versions will refuse such keys, and `age-keygen` creates
  post-quantum keys (docs/OPERATIONS.md, "Backups"). Still open, as
  docs/SECURITY.md lists: busybox CVE-2026-38753, CVE-2025-60876,
  CVE-2026-124747 and CVE-2026-38755, krb5 CVE-2026-155441 (kadmind,
  which the image does not run; fixed in krb5 1.22.5 of 2026-12-19) and
  gosu's Go 1.24.6.
- `skriptor/frontend` and `skriptor/minio`: base image Alpine 3.24.4 →
  3.25.1 (`sha256:deacde40…`, published 2026-12-16). `skriptor/minio`
  installs the same MinIO server (RELEASE.2025-10-15T17-29-55Z) and client
  from Alpine 3.25, built with Go 1.27.3 instead of 1.26.9, which closes
  GO-2026-6809 (crypto/x509 now distrusts compromised intermediate
  certificates). The MinIO data needs no migration: the usual update
  (docs/OPERATIONS.md, "Updates & rollback") rebuilds both images. Still
  open, as docs/SECURITY.md lists: the advisories of the Go modules MinIO
  is built with, and the standard-library fixes of Go 1.27.4 and 1.27.5
  (GO-2026-6859, GO-2026-7037 and others); Alpine 3.25 has both Go
  releases but has not rebuilt the two packages with them yet.
- `skriptor/frontend` build stage: Node.js 22.23.5 → 22.24.0
  (`node:22.24.0-alpine`, `sha256:83d923b3…`, published 2026-12-16), a
  security release. It fixes four high advisories: CVE-2026-143941 (a
  client could crash an HTTP/2 server that sends a file with
  `respondWithFD()`), CVE-2026-143942 (a TLS client could keep
  `socket.authorized` after renegotiating with an untrusted
  certificate), CVE-2026-143943 (a certificate with only a DNS name
  could authenticate a bracketed IPv6 address) and CVE-2026-143948 (a
  PEM public key with encryption headers could block the process at a
  passphrase prompt); ten medium ones in TLS session resumption,
  certificate and CRL checks, HTTP/2 and proxy URLs; and one low one.
  It also bundles OpenSSL 3.5.10 instead of 3.5.9. Node runs only while
  the image is built (`npm ci`, which checks every package against the
  lock's hash, and the Vite build); the image keeps just the built
  files on Alpine, so running installations are not affected. npm stays
  10.9.9.
- Backend: SQLAlchemy 2.1.9 → 2.1.10 (`backend/pyproject.toml`, both
  locks). SQLAlchemy now refuses identifiers and inline literal values
  that contain one of its internal placeholder tokens (such as
  `__[POSTCOMPILE_name]`): it used to replace that text when executing
  the statement, so where such a name or value came from untrusted input,
  SQL could be injected. Skriptor passes values as bound parameters,
  which this never affected, and builds no SQL identifier from user
  input. SQLAlchemy also fixes ORM bugs, among them how bulk UPDATE and
  DELETE keep the objects loaded in the session in step with the
  database. No migration and no configuration change. The GPU worker
  installs it from `pyproject.toml` on its next build;
  `requirements-gpu.lock` does not pin it.
- CI job `images`: the BuildKit daemon that builds the images,
  `moby/buildkit` v0.35.1 → v0.35.2 (pinned by digest,
  `sha256:806a47f6…`). It closes GHSA-43mw-2ggh-m759 and
  GHSA-vwjg-v86h-w7hx (high: a crafted local build context or client
  could write outside BuildKit's state directory), GHSA-629v-58qm-3gw6,
  GHSA-8xhm-pfx2-vgm2, GHSA-jhrp-65gh-wmqg and GHSA-5xgc-gv33-27m7
  (malformed requests or trace data could crash the daemon),
  GHSA-9524-c648-7r6j and GHSA-2mhm-hpgm-wp93 (a Git server or an
  ambiguous ref could poison the build cache) and GHSA-q3w6-f9jc-6rqw
  (unsigned text appended to a signed Git tag was accepted). The job
  builds only the repository's Dockerfiles from its checkout, without
  Git sources, in a daemon that lives only as long as the job, and
  pushes no image. The pin applies to the CI only: an installation
  builds with the BuildKit of its own Docker Engine.
- Frontend dev dependency jsdom 31.0.1 → 31.3.0, the browser environment
  of the unit tests. It requires undici 8.14.1 instead of 8.13.1, which
  closes thirteen advisories that undici published on 2026-12-04, seven
  of them high (among them GHSA-fgj4-8x8v-fqhm: after a cross-origin
  redirect the target's certificate was checked against the first
  host's name), in its redirect, retry and cache interceptors, its proxy
  agents, its `stream()` API and its HTTP/2 client. The tests reach no
  server: they replace `fetch` and `XMLHttpRequest`. The advisories are
  not yet in GitHub's advisory database, so neither Dependabot nor the
  CI's `npm audit` reports them yet. It also requires tough-cookie
  6.1.1, which applies the rules of `__Host-` and `__Secure-` cookies
  whatever the case of the prefix and no longer overflows the stack on a
  large serialized cookie jar (the tests replace `document.cookie`).
  Also moved: whatwg-url 17.3.2, jsdom's lru-cache 11.6.0, bcp-47 3.0.1,
  bcp-47-match 3.0.0 and the new character-entities 2.0.2. jsdom 31.1
  adds `matchMedia()`, so the theme test for browsers without it now
  removes jsdom's first; 31.3 supports XPath namespace resolvers and
  fixes XPath, DOM and iframe bugs (the tests use no XPath). The tests
  pass with the same coverage, and nothing of jsdom ships in `dist`.
- Backend: urllib3 2.8.0 → 2.8.1, PyYAML 6.0.4 → 6.0.5, idna 3.21 → 3.22,
  pycryptodome 4.7.0 → 4.8.0 and opentelemetry-api 1.45.3 → 1.46.1,
  dependencies of minio, uvicorn, httpx and fastapi (both locks; no other
  pin moves). urllib3, through which the api and the CPU worker read objects
  from MinIO, closes GHSA-3964-798m-7ccq (a negative chunk size made it
  buffer a streamed response without limit) and GHSA-8qhf-47q9-4g2j (a gzip
  response could repeat its data until memory ran out), both high; only
  MinIO itself, or whoever can alter the plain-HTTP traffic to it inside the
  Compose network, could send such a response. Its two other advisories need
  a proxy (GHSA-rhw4-jf8v-p749) or brotlicffi (GHSA-c576-wqhc-7pm8), neither
  of which Skriptor uses. PyYAML closes CVE-2026-142207 (CPU exhaustion
  through long base-60 integers); only uvicorn imports it, to read a
  `--log-config` file, which the image does not pass. idna now applies the
  Bidi rule (RFC 5893) to every label of a domain name that has a
  right-to-left label. pycryptodome is used only by minio's admin client,
  which Skriptor does not use, and with opentelemetry-api 1.46 fastapi's
  built-in telemetry stays off, as no OpenTelemetry SDK is installed. The
  GPU worker still installs urllib3 2.8.0, idna 3.21 and opentelemetry-api
  1.45.3 from `requirements-gpu.lock`, which changes only after a check on
  the GPU.

### Added

- **Privacy notice and legal notice links in the admin area**
  (docs/OPERATIONS.md, "Privacy notice and legal notice"). The new card
  "Legal links" under Administration, between "Pilot mode" and "Retention &
  deletion", sets the links to the operator's privacy notice and legal
  notice that the sign-in page, the waiting page of pilot mode and the footer
  show; a save applies at once, the footer of the open page included (the
  SPA fetches `/api/branding` again). The links live in the runtime settings
  row (new columns `privacy_url` and `imprint_url`, at most 2048 characters,
  migration `0008`), and `PRIVACY_URL` and `IMPRINT_URL` are now only their
  initial values: `0008` copies them into the row, as does the seed of a
  missing row, and later changes in `.env` have no effect. The new switch
  `LEGAL_LINKS_LOCKED` (default `false`, read by the `api` service only)
  keeps the `.env` values authoritative instead ("config as code"): the card
  is read-only with a notice, and the admin API refuses changes with `409`,
  as with `RETENTION_LOCKED`. `GET /api/admin/settings` adds `privacy_url`,
  `imprint_url`, their `.env` values `privacy_url_env` and `imprint_url_env`,
  and `legal_links_locked`; `PUT` takes `privacy_url` and `imprint_url`, each
  optional, `""` removing the link. The API checks every link like the
  environment (an absolute http(s) URL with a host, or a path that starts
  with a single `/`; no whitespace, control characters or backslashes; at
  most 2048 characters, a limit that now also applies to `PRIVACY_URL` and
  `IMPRINT_URL` at startup) and answers `422` with a German message
  otherwise; the card checks the same before it sends. Every change writes
  the audit event `legal_links_changed` with the old and new value of each
  link that changed (URLs, no personal data). `/api/branding` keeps its
  shape and reads the row by its primary key (not at all while locked); if
  the database cannot be read, it logs `legal_links_unavailable` and serves
  the `.env` values, so the sign-in page still loads. `.env.example` and the
  README describe the switch.
- **Version and update check in the admin area** (docs/OPERATIONS.md,
  "Version and update check"). The new card "System" under Administration
  shows admins the running version, the build (the first seven characters
  of the commit, the whole SHA as a tooltip; "unknown (no release archive)"
  in a git checkout) and a link to the releases page on GitHub, from the new
  admin endpoint `GET /api/admin/system` (`version`, `revision`,
  `releases_url`, `update_check`, `update`). The version stays out of the
  footer and `/api/branding`: the app does not tell anonymous visitors
  which version runs. `backend/app/version.py` is now the backend's single source of the
  version (FastAPI's `version` reads it), and `backend/tests/test_version.py`
  keeps it in step with `pyproject.toml`, `frontend/package.json` and the
  image tag. The build comes from the new `backend/app/REVISION`:
  `git archive` and GitHub's source tarballs write the commit's SHA into it
  (`export-subst` in the new `.gitattributes`), so an installation from such
  an archive knows its commit without a `.git` directory in the image; only
  a full 40-character SHA counts. With `UPDATE_CHECK=true` (default `false`)
  the card also says whether a newer release exists: only when an admin
  opens the admin area, at most once a day (an hour after a failure, one
  lookup at a time, kept in the API process), the API asks `api.github.com`
  for the tags of `UPDATE_CHECK_REPO` (default `nilsmodel/skriptor`; any
  value other than a GitHub `owner/name` stops the API at startup): HTTPS, a
  5 s timeout, no redirects, no credentials or cookies, a generic
  User-Agent, the answer cut off at 1 MiB. Only plain release tags
  (`v1.2.3`, no pre-releases) count, the links shown are built from the
  repository and the tag and never taken from the answer, and a failure
  shows "Check failed" and logs no part of the answer. GitHub sees the
  server's IP address, no user data and nothing that identifies the
  installation (docs/PRIVACY.md, section 3); with the check off, the API
  sends no such request, and the browser opens GitHub only when an admin
  follows a link. Both variables reach only the `api` service; `.env.example`
  and the README describe them.
- **Project website** (`site/`): a single page in English (the default),
  German and French with what Skriptor does, its features, screenshots,
  privacy by design (only what the README's "Privacy" section says), the
  quick start and links to the guides in the page's language. An editorial
  layout on a twelve-column grid, light or dark as the system prefers: the
  headings in Instrument Serif, the text in the system's sans serif and the
  labels in its monospace; the brand blue is kept for focus and motion,
  with a deeper shade of it for links. The two Instrument Serif files (latin
  subset, SIL Open Font License, licence in `site/assets/fonts/OFL.txt`)
  come from the site itself and are preloaded; until they have loaded, Times
  New Roman (Liberation Serif on Linux, Noto Serif on Android) stands in,
  scaled to their height and, for each language, to the widths of its
  headline, so the headline breaks into the same lines with either font at
  almost every width and the swap moves almost nothing. The features are a
  ledger of eight rows with a speaker bar each, in the two speaker inks by
  turns; privacy is a floor plan of rooms of three sizes; each guide's title
  carries the headline's boundary corners. On phones each screenshot shows
  one readable part of the window; the title bars' file names and sizes are
  read out to screen readers. One small script, `site/assets/site.js`,
  marks the headline word by word the way WhisperX aligns a transcript (a
  cursor hops through the words once and leaves corner marks at the edges
  of each word) and then hands off to a voice lane above the sample
  transcript, on phones and on screens at least 56rem tall: a field of
  dots in the two speakers' inks, an illustration drawn from a fixed model
  of the sample's four timestamps, not from audio, through which a head
  runs over the excerpt's ten seconds at a quarter of their speed while
  each line of the transcript appears on its own timestamp; afterwards the
  pointer can scrub it. The script also lets what is below the fold rise
  once as it comes into view, types the quick-start commands as they come
  into view, and adds a copy button that copies the commands without their
  comments (a zsh without `interactivecomments` would run those). Drawn in
  CSS: a language switch made from the top of a page morphs the headline (a
  cross-document view transition); where the sample stands beside the lead,
  a playhead crosses the ruler under the hero as it scrolls away, on ticks
  of the excerpt's seconds, reading only 00:00 and the sample's own
  timestamps; each speaker bar draws just after its row as the script
  reveals the row; and once the script reveals the footer wordmark, the
  cursor's rule and corners sweep it. Where the script runs, this CSS
  motion also depends on it: the script skips the morph on Back and Forward
  and from or to a scrolled page, keeps the playhead hidden while the voice
  lane plays, and moves the fades of the lane, the sample and its lines to
  the hand-off from the headline's cursor (holding them while they are out
  of view). Every page is complete without the script, all of this ends
  within 5 s of the page's first frame or follows the scroll, and with
  reduced motion nothing moves. Every page sets the same
  Content-Security-Policy (`default-src 'none'`, `'self'` only for scripts,
  styles, fonts and images) and loads nothing from elsewhere: no analytics,
  cookies or third-party fonts. `scripts/build-site.sh` assembles it in
  `_site/` (git-ignored) with the screenshots from `docs/img/` and the logos
  from `frontend/public/`, so no image is kept twice.
  `.github/workflows/pages.yml` publishes it at
  https://nilsmodel.github.io/skriptor/ on every push to `main` that changes
  it, and on demand: the token has no permissions by default, the build job
  only reads the repository and its Pages settings, the deploy job gets only
  the Pages and ID-token permissions a deployment needs, and the four GitHub
  actions are pinned by commit. `backend/tests/test_site.py` checks the
  assembled site: the same sections in all three pages, the language
  attributes and switcher, alt texts and image sizes, the screenshots' title
  bars against the files, every relative link, the quick-start commands
  against the README, and that every link to the documentation names a file
  in the page's language. It also checks that a page loads nothing else: the
  same policy on every page, one deferred script of the site's own, the two
  preloaded fonts, a stylesheet that loads only those fonts, and a script of
  at most 9,728 bytes in which a scan finds none of the APIs it knows of
  that could load or send anything, navigate, parse markup or read the
  canvas back, no property reached through a string literal, and only its
  own few kinds of element; that the stylesheet hides nothing without the
  script (inside the motion block only on classes the script adds, and
  keyframes only where they start), and the script nothing above the fold
  or where it could not show it again (the reveals, the paused fades of the
  sample and the typing covers), and that it reads reduced motion once and
  then follows its change event; that the motion, the stylesheet's
  and the script's own, moves only transforms and opacity and never runs
  for ever, the morph no box, and the playhead reads only 00:00 and the
  sample's own timestamps; that the copy button copies exactly the
  README's commands; and
  it checks the workflow's triggers, permissions and pins. The check of
  section references in `backend/tests/test_docs_languages.py` reads only
  the text of an HTML page, not its attributes.

### Changed

- Frontend dev dependencies js-yaml 5.5.0 → 5.6.0, with which
  `vite.config.ts` loads the i18n dictionaries at build time, and
  @types/react 18.3.32 → 18.3.33. js-yaml fixes bugs in dumping YAML,
  which Skriptor does not use, and now also quotes strings that look like
  numbers where the number would overflow. Its loader now rejects content
  after a document end marker (`...`) on the same line, which none of the
  dictionaries has, and otherwise reads them as before: they give the
  same objects. @types/react only reformats its declarations. Neither
  closes an advisory, and nothing of either ships in `dist`.
- CI: astral-sh/setup-uv 10.4.0 → 10.4.2 (pinned by commit SHA). The release
  no longer ignores `download-from-astral-mirror: false` for the version
  manifest (the CI does not set it) and knows the checksums of uv 0.13.10 to
  0.13.12. It closes no advisory: its lock file and built `dist/` code
  bundle the same npm packages as 10.4.0, among them undici 6.24.1 and
  8.11.0 (GHSA-2m5v-pch6-74hx). The workflow still passes uv 0.13.10's
  checksum itself, so a uv version the action does not know yet is never
  checked only against the manifest it downloads. docs/SECURITY.md,
  "Dependencies in the GitHub Actions", names 10.4.2; every other action the
  workflows pin is at its latest release; actions/upload-pages-artifact
  v5.0.1 (2026-12-17, inside the 7-day cooldown) still bundles undici 6.23.0
  through upload-artifact v7.0.1, so the bundled advisories stay open until
  new releases fix them.
- Backend: fastapi 0.165.1 → 0.168.1 (`backend/pyproject.toml`, both
  locks). 0.165.2 fixes logging with OpenTelemetry 1.46, which the locks
  now have (opentelemetry-api 1.46.1, see Security). The feature releases
  0.166.0 to 0.168.0 add lifespan dependencies
  (`Depends(scope="lifespan")`, set up once at startup), `Annotated`
  types in `dependencies=` lists and dependencies written with
  `@contextmanager` or `@asynccontextmanager`. Skriptor uses none of
  them. At startup the app now looks through its routes' dependencies for
  lifespan dependencies; it finds none and calls no dependency there, so
  requests are handled as before. 0.168.1 changes only the
  documentation. It closes no advisory. No migration and no
  configuration change; the GPU worker installs the new version from
  `pyproject.toml` on its next build.
- Backend: uvicorn 0.55.0 → 0.58.0, psycopg 3.3.9 → 3.3.10, redis-py
  8.2.0 → 8.2.1, prometheus-client 0.26.0 → 0.27.0, pyotp 2.12.4 →
  2.12.5 and, for development, ruff 0.17.6 → 0.17.7
  (`backend/pyproject.toml`, both locks). uvicorn adds the opt-in
  `--limit-connection-max-age` and `--timeout-lame-duck`, which the image
  does not set, and now prefers the zttp and zuvloop packages where they
  are installed; the images install neither, so the api keeps httptools
  and uvloop. Its other fixes concern HTTP/2, `--uds` and the h11
  protocol, none of which the api uses. psycopg fixes, among others,
  prepared statements left on the server after an empty or failing query
  and wrong values sent for out-of-range numbers in binary format (now an
  error). redis-py fixes bugs, most of them in cluster, Sentinel and
  re-authentication code, which Skriptor does not use. prometheus-client
  now refuses, among others, duplicate label names and histogram buckets
  that do not strictly increase when a metric is created; Skriptor's
  metrics have neither, and `/api/metrics` returns the same series. pyotp
  now writes a `/` in the label of a new 2FA enrolment's `otpauth://`
  link (in the brand name or the e-mail address) as `%2F`, as it already
  did for `@`, `:` and other reserved characters; enrolled secrets keep
  working. None of them closes an advisory. No migration and no
  configuration change; the GPU worker installs the new runtime versions
  from `pyproject.toml` on its next build.
- CI tools in `ci/`: re-locked with `make lock-ci UV_ARGS=--upgrade`,
  which takes only releases at least 7 days old. Bandit, zizmor and
  pip-audit keep their versions and Semgrep stays at 1.189.0 (see
  Security); only their dependencies move. Job `sast`: cryptography
  50.0.2 → 51.0.1, protobuf 6.33.6 → 7.37.0, wrapt 1.17.3 → 2.5.2,
  pydantic-settings 2.16.3 → 2.16.4, uvicorn 0.55.0 → 0.56.0 and idna
  3.20 → 3.22. Job `audit`: filelock 4.3.2 → 4.5.2, pip 26.3 → 26.3.1,
  platformdirs 4.14.9 → 4.14.10 and idna 3.20 → 3.22. The three major
  versions are within the ranges that pyjwt and OpenTelemetry declare,
  and `semgrep scan` loads all three at startup (its command line imports
  its MCP and OpenTelemetry modules, but starts no MCP server and does
  not trace); the jobs `sast` and `audit` pass with them and still find
  nothing. None of the moves closes an advisory: Semgrep still pins mcp
  1.29.0 and wcmatch 8.x (docs/SECURITY.md).
- Frontend: the indirect dev dependencies re-locked with `npm update`,
  within the ranges the lock already allowed and with releases at least
  seven days old; no direct dependency and no runtime package moves.
  Among the 58 moved entries: rollup 4.68.8 → 4.70.2 (and its 26
  platform builds), with which Vite bundles `dist`, the Babel packages
  → 7.29.17, 7.29.18 or 7.29.19, postcss 8.5.33 → 8.5.35, tough-cookie's
  tldts 7.6.1 → 7.6.8, the coverage packages of Vitest and the browser
  data of caniuse-lite and electron-to-chromium. `dist` stays the same
  byte for byte, and the type check, the tests and their coverage are
  unchanged. None of the moves closes an advisory.

### Fixed

- A test of the retention preview looked for the host name `example.com` in
  audit rows to show that no fixture address was logged there. GitHub's
  CodeQL scan reported this as incomplete URL sanitization
  (`py/incomplete-url-substring-sanitization`), a rule that flags any such
  substring test of a host name, whatever it is for. The test now looks for
  `@example.com`, which every fixture address contains, and a unit test
  (`backend/tests/test_sast_suppressions.py`) keeps host names out of
  substring tests in the Python code. No application code changed.
- The weekly CI run failed in the job `sast` on code that had not changed:
  new Semgrep registry rules block RSA keys under 3072 bits
  (`insufficient-rsa-key-size`) and every elliptic curve but P-384 and
  P-521 (`insufficient-ec-key-size`), and both flagged keys the tests
  generate. The fake IdP's RS256 signing keys (`backend/tests/fakes.py`)
  now have 3072 bits instead of 2048, and the throwaway CA and relay
  certificates of the SMTP TLS tests use P-384 instead of P-256. The tests
  check the same as before: neither TLS context pins a curve, and the OIDC
  code does not depend on the key size. No other key in the repository was
  flagged, and no application code changed.
- Layout, mostly on phones and tablets: a file name or an e-mail address
  without spaces could not wrap, so the page grew wider than the screen
  and scrolled sideways.
  This hit the job's title, which also pushed its status badge off the
  screen up to 1024px, the waiting page's text, the address on the account
  page and in the label of the delete form, the chosen file in the upload
  area and admin messages that quote an address. From 641px up such a
  name also widened the job list and the user table past their card and
  hid the columns on the right. These names now break where they have to,
  and the long labels of the retention preview no longer run over their
  numbers. The top bar scrolled away after the first screen, and below
  1180px the menu button with it; it now stays at the top, and its open
  menu scrolls on its own when it is taller than the screen. Up to
  1180px, buttons, fields, selects, checkboxes with their label, the
  theme switch and the links that stand alone (privacy notice, imprint,
  retention periods, change password and others) are now at least 44px
  tall, so they are easier to tap; many were 24 to 39px. Status badges in
  the job list and on phones no longer break into two-line pills, the top
  bar's admin link and sign-out button no longer break onto a second line
  just above 1180px, and the halves of the approval filter have rounded
  corners on phones, where their labels can wrap.

### Documentation

- The repository is public on GitHub, with CodeQL code scanning (GitHub's
  default setup: GitHub Actions, JavaScript/TypeScript and Python, on every
  push to `main`, on pull requests to `main` other than from forks, and
  weekly), secret scanning with push
  protection, and private vulnerability reporting (SECURITY.md).
  docs/SECURITY.md, "Static analysis (SAST)", no longer says CodeQL will
  follow: it describes the setup, where its results are, and how a finding
  is handled (fixed, or dismissed in GitHub with a written reason). It also
  names the three findings of the first scan that were dismissed, and why:
  the manual E2E test writing a changed bootstrap admin password into its
  Docker secret, `create-admin` printing the password it generated, and the
  SHA-1 that the Pwned Passwords range API requires.
- docs/SECURITY.md, "Dependencies in the GitHub Actions": the list is now
  checked against each pinned action's built `dist/` code, not only its lock
  file. It adds the Pages actions (deploy-pages bundles two undici copies)
  and the permissions of the Pages deploy job, keeps setup-node 7.2.0 (its
  undici 6.29.1 closes GHSA-2m5v-pch6-74hx, but it still bundles
  fast-xml-parser, minimatch and smol-toml with advisories), drops tar,
  which no action bundles, and names the critical advisories, which affect
  two packages: handlebars 4.7.9 in the Docker actions (which compile no
  template from outside the workflow file) and form-data 4.0.0 in
  deploy-pages. It also says that the undici advisory GHSA-2m5v-pch6-74hx
  only drops functions in `Agent`'s `tls` option, such as a custom
  `checkServerIdentity`, and that no action passes any.
- docs/SECURITY.md, "Known limitations" and its overview table, as of
  2026-12-19. The Debian item no longer lists the critical CVE-2026-135736
  in ffmpeg/libav* of the CPU worker, which Debian fixed on 2026-12-05
  (DSA-6684-1, 7:7.1.6-0+deb13u1): the CI's builds have the fix, and an
  installation gets it whenever the worker's ffmpeg layer is rebuilt (see
  Upgrading from 0.3.0). Other ffmpeg CVEs that Debian postpones for trixie
  stay open. Caddy now also lists the standard-library advisories that Go
  1.27.5 fixes (its binary is built with Go 1.27.3, like MinIO's). Caddy and
  Redis list the busybox fixes Alpine made on 2026-12-16 and 2026-12-17
  (CVE-2026-38753, CVE-2026-38754, CVE-2025-60876, CVE-2026-124747,
  CVE-2026-38755), PostgreSQL those of 2026-12-17 next to CVE-2026-38753;
  none of the three images has them yet, and the two in busybox `wget`
  cannot be reached, as only the healthchecks of Caddy and MinIO call it,
  with a fixed loopback URL. `skriptor/frontend`, `skriptor/minio` and
  `skriptor/backup` get these fixes with `apk upgrade` when built on amd64;
  on arm64 only once Alpine updates its aarch64 package index for 3.25,
  which has not changed since 2026-12-15. Keycloak no longer lists OpenJDK
  CVE-2026-91403 as open. The item promised a rebuild with a patched Red Hat
  package, but Red Hat marks java-21-openjdk in RHEL 9 "Will not fix":
  RHEL's OpenJDK takes its trusted CAs from the system store, and the fix is
  ca-certificates 2026.2.92_v9.0.319-90.3.el9_8 (RHSA-2026:88459), which
  26.8.3-0 has; quay.io's scan of 26.8.2-4, which has the same
  ca-certificates, lists no OpenJDK finding. New are urllib3 2.8.0 in the
  GPU worker (the reachable GHSA-3964-798m-7ccq and GHSA-8qhf-47q9-4g2j,
  both high, and GHSA-rhw4-jf8v-p749, high, and GHSA-c576-wqhc-7pm8, medium,
  which need a proxy or brotlicffi), which `requirements-gpu.lock` keeps
  until a check on the GPU, and, in the GitHub Actions item, the undici
  advisories in range of each bundled copy, counted per copy with the high
  ones by ID; it named only GHSA-2m5v-pch6-74hx before. setup-node 7.2.0 is
  affected too, by GHSA-fgj4-8x8v-fqhm, GHSA-5p8q-mfqp-v63m and
  GHSA-h5rf-4xrf-76mc of 2026-12-04.
- docs/GPU.md and docs/SECURITY.md no longer say that the current
  `requirements-gpu.lock` has not been tried on the DGX Spark: its image
  was built there and jobs with diarization finished. They now say that
  its alignment is not confirmed yet, since the worker skips a failed
  alignment with only a warning, and how to check it (`align_done` in the
  worker log). The pointer to the lock update now names the 0.3.0 section
  instead of Unreleased. SECURITY.md lists 0.4.x as the supported line
  (0.3.0 had left it at 0.2.x).

## [0.3.0] — 2026-12-09

### Upgrading from 0.2.0

Database migrations `0002` to `0007`, a new always-on service `maintenance`,
a new volume `erasurejournal` and new secret files. Read this before
updating an existing installation; the general procedure, with the values
to note for the way back, is in docs/OPERATIONS.md, "Updates & rollback".

1. **Back up first** (and MinIO, if you back it up). The commands read the
   database user and name from the container, so they also work with your
   own `POSTGRES_USER` and `POSTGRES_DB`:

   ```bash
   install -d -m 700 backups-pre-update
   D=backups-pre-update/$(date +%Y%m%d-%H%M%S)
   docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -F c' \
     > "$D-app.dump"
   # only with the bundled Keycloak (profile keycloak):
   docker compose exec -T keycloak-db pg_dump -U keycloak -d keycloak -F c > "$D-kc.dump"
   ```

   Migration `0006` replaces the e-mail addresses in audit rows by their
   reference and clears the display names of SSO accounts during the automatic
   `migrate`; that cannot be undone. The dump is also the cleanest way back.
   Keycloak 26.8.2 migrates the realm data on its first start, and 26.8.0
   cannot take that back (see Changed; docs/OPERATIONS.md, "Image pinning").
2. **Rebuild and start. Run `make secrets` before any `docker compose up`:**
   the new `docker-compose.yml` mounts the new secret files
   `secrets/minio_app_access_key` and `secrets/minio_app_secret_key` (the
   MinIO service user) and `secrets/smtp_password` (optional, created empty),
   and a plain `docker compose up` fails without them. `make secrets` adds
   missing files, overwrites none and shows no existing password (see
   Security); `make up` runs it itself. Before the build:
   - Remove an `IMAGE_TAG` line from `.env` that names a 0.2.0 tag (or an
     interim build you no longer need): the 0.3.0 images carry the tag
     `0.3.0`, so the 0.2.0 images stay for the way back (step 6). Never
     build 0.3.0 under the tag `0.2.0`.
   - With the `backup` profile, set `BACKUP_AGE_RECIPIENTS`: the new
     `pg-backup` does not start without it (see Changed, "Backup profile
     upgrade").
   - If a job is running, drain the worker (docs/OPERATIONS.md, "Drain"):
     the old containers still get Docker's 10-second stop timeout.

   Then `make up`, or `make secrets && docker compose up -d --build`; both
   start the profiles in `COMPOSE_PROFILES` of `.env`. `make up-gpu` starts
   `gpu,keycloak` instead, whatever `.env` says (no `backup`, and the
   bundled Keycloak even next to an external IdP). The new
   `docker-compose.yml` rebuilds Skriptor's own images on every `up`
   (`pull_policy: build`); with `--no-build` Compose would start
   `maintenance` from the old API image (it restarts with `No module named
   app.maintenance`) and leave the database at `0001`. MinIO now runs from
   the new self-built image `skriptor/minio` (see Security) on the existing
   `miniodata` volume; the old `minio/minio` and `minio/mc` images are no
   longer used, but keep them (`docker save`) as long as you may go back:
   Docker Hub no longer serves them, and the way back (step 6) starts them
   again. `migrate` runs `0002` to `0007` (`0002` re-encrypts the stored
   TOTP secrets under their own key, see Security); `maintenance` and, with
   the `backup` profile, `pg-backup` are (re)created with the new volume.
   With the bundled Keycloak, switch the existing realm to the new scope
   mappings once (see Security, "Bundled Keycloak realm").
3. **What happens at once:** an installation that already has accounts starts
   in preview (`0003`): nothing is deleted by period until an admin activates
   retention, also with `RETENTION_MODE=on` and `RETENTION_LOCKED=true`. The
   first run removes the old lifecycle rules of `minio-init` (uploads after 3,
   transcripts after 30 days), so **until activation nothing in MinIO expires
   any more**. The steps that run in every mode start right away: stuck jobs
   are failed, pending account erasures finished, and orphaned objects
   removed (files earlier versions left behind; held back when suspiciously
   many, see below). `0007` seeds the erasure journal from the audit log.
4. **Review and activate soon:** "Calculate preview" under Administration →
   "Retention & deletion" (or `make retention-preview`), then "Activate
   retention". Until then recordings and transcripts are kept without limit.
5. **The restore procedure changed** (docs/OPERATIONS.md, "Backups"): restore
   into an empty database, run `migrate`, export the erasure journal before and
   replay it after, start `maintenance` last.
6. **Way back:** restore the dumps from step 1. Otherwise approve or reject
   the accounts waiting for approval, finish pending erasures (`make
   finish-erasures`), stop `api`, `maintenance` and the worker, and run
   `docker compose run --rm migrate alembic downgrade 0001` with the new
   image before starting the old one. The downgrade refuses while an account
   erasure is pending (0.2.0 could never finish it), disables accounts still
   waiting for approval (0.2.0 would let them in) and re-encrypts the TOTP
   secrets back to the old key (`0002`). Runtime settings, the run log,
   activity timestamps and the erasure journal table are lost, `0006` stays
   as it is, and the old `minio-init` adds its 3- and 30-day lifecycle rules
   again. The old API and workers use the MinIO root credentials again; the
   service user stays in MinIO, unused. With the bundled Keycloak, restore
   its dump from step 1 either way. Then start the 0.2.0 images with the old
   `docker-compose.yml` (docs/OPERATIONS.md, "Updates & rollback", rollback
   step 4), with `--remove-orphans`: the old file does not know
   `maintenance`.

### Security

- `make secrets` (`scripts/gen-secrets.sh`) prints a password only in the
  run that creates its file. Before, every run ended with the passwords of
  the Keycloak admin, the bootstrap admin and the demo users, also when the
  files already existed, so the update step "run `make secrets` first" put
  live credentials into the terminal, its scrollback and CI logs. Existing
  passwords are now named by their file only; files, formats and permissions
  stay as they were. If such output was seen or logged elsewhere (shared
  screen, CI), change those passwords: the Keycloak admin in the admin
  console, the demo users in Keycloak, the bootstrap admin in the app.
- The login page shows only its own error texts. `/login?error=<code>` is
  meant to pick one of them, but for an unknown code the page showed
  `login.errors.<code>`, i.e. text taken from the link, so anyone could put
  words of their choosing into the login page's error box through a link.
  Unknown codes now show the generic "Sign-in failed."; the codes the SSO
  callback sends keep their texts.
- react-router-dom 6.30.6 → 7.18.7: fixes GHSA-wrjc-x8rr-h8h6,
  GHSA-337j-9hxr-rhxg, GHSA-7m2v-44vx-v55w and GHSA-x8j4-g9rr-8j87 (none was
  exploitable with the declarative `BrowserRouter` the SPA uses). No code
  changes were needed.
- Frontend dev toolchain: Vite 5.4.21 → 7.3.8, Vitest 2.1.9 → 5.1.2, and in
  the lock nanoid 3.3.20, source-map-js 1.3.0 and ws 8.23.1. The unmaintained
  `@modyfi/vite-plugin-yaml`, which pinned js-yaml 4.1.0, is replaced by a
  small YAML loader in `vite.config.ts` on js-yaml 5.5.0. This closes all 11
  packages `npm audit` flagged in the dev dependencies (2 critical: tinypool
  GHSA-5gmw-xhrv-c9v3 / GHSA-85c8-ppgw-ccpr, Vitest UI GHSA-5xrq-8626-4rwp;
  further the Vite dev server and launch-editor, `@vitest/mocker`, esbuild,
  js-yaml merge keys, nanoid, source-map-js and ws advisories). None of these
  packages ships in `dist`; `npm audit` now reports 0 vulnerabilities, dev
  dependencies included.
- dnspython 2.9.0 → 2.9.2 in `backend/requirements.lock`
  (GHSA-vvf4-9x63-8xvv; not reachable, email-validator runs without DNS
  checks).
- pytest 8.3.4 → 9.2.0 (GHSA-6w46-j5rx-g56g). A backend dev dependency:
  it runs the tests and is in no image.
- Worker ML stack (see Changed): transformers 4.57.6 → 5.24.1
  (GHSA-69w3-r845-3855, GHSA-29pf-2h5f-8g72, GHSA-fgcw-684q-jj6r,
  GHSA-xrqw-3rrv-vx5w, GHSA-x9r9-c232-4q39: code execution or file writes
  through a crafted model repository, in the Trainer, `save_pretrained`,
  LightGlue and custom-generation paths, none of which the workers use) and
  nltk 3.10.0 → 3.10.4 (51 advisories, among them the critical
  GHSA-x99w-6fgc-pmfw and GHSA-m4rf-3fr8-xwx3, mostly in corpus readers,
  parsers, external-tool wrappers and the downloader; the workers use nltk
  only to split sentences with the punkt_tab data built into the image).
- GPU worker lock (`backend/requirements-gpu.lock`), which still held the
  July versions while the CPU worker resolves current ones at build time:
  aiohttp 3.14.3 → 3.14.5 (16 advisories, e.g. GHSA-5wr8-gcqf-gqf3, in its
  HTTP server, cookie and WebSocket code; it comes in through fsspec, and the
  workers run no aiohttp server), lightning and pytorch-lightning 2.6.5 →
  2.6.6 (GHSA-qqmf-gpg7-g8gw: code execution when loading a crafted
  checkpoint), multidict 6.7.1 → 6.9.1 (GHSA-54p9-h82j-f925) and
  OpenTelemetry 1.44.0 → 1.45.3 (GHSA-xcq7-p3pf-p88h, GHSA-mf5v-w3w3-f6cg:
  ReDoS in the trace-context header parsers; the SDK is switched off in the
  workers), with yarl 1.25.1 for aiohttp. pip-audit reports no known
  vulnerability in the GPU lock any more, and CI now runs it on that lock.
- GPU worker: the lock now also replaces packages of the NGC 25.10 base that
  have known vulnerabilities and that the base install (`pip install .`)
  kept, because they still satisfy its open-ended requirements: urllib3
  2.5.0 → 2.8.0 (six advisories, e.g. GHSA-8988-9cw3-xx77; minio-py sends all
  of the worker's S3 traffic through it), certifi 2025.10.5 → 2026.11.20
  (GHSA-6q48-6c7w-9gw2: removes the emSign roots whose intermediate keys
  were compromised), anyio 4.11.0 → 4.16.0, filelock 3.20.0 → 4.3.2
  (GHSA-69hj-f68j-2879 and three more; the Hugging Face hub locks its cache
  with it), fsspec 2025.9.0 → 2026.9.0, requests 2.32.5 → 2.34.2, protobuf
  6.33.0 → 6.33.6 (GHSA-7gcm-g887-7qv7) and Pillow 12.0.0 → 13.0.0 (62
  advisories in image decoders the worker does not use). These are the
  versions the CPU worker resolves, except protobuf, which stays on the 6.x
  line of the NGC base. NGC's msgpack 1.1.2 → 1.2.4 as well
  (GHSA-6v7p-g79w-8964: out-of-bounds read when an `Unpacker` is reused;
  GHSA-j586-36cw-2gc2: memory leak when `strict_map_key` fails): kombu
  imports it when the worker starts, although Celery accepts only JSON here
  and refuses msgpack messages before decoding them. idna 3.21 (NGC ships
  3.11, which httpx2 rejects: it needs 3.18 or newer) and the OpenTelemetry
  packages (1.45.3) take the versions of `backend/requirements.lock`. The base
  install of `Dockerfile.gpu` resolves opentelemetry-api freely (fastapi needs
  1.44 or newer, NGC ships none) and may put in a newer release, which the
  lock moves back to 1.45.3. NGC packages the worker never imports keep their
  versions (docs/SECURITY.md, "Known limitations").
- CPU worker: torch 2.8.0 → 2.15.0 (see Changed), which whisperx's own
  `torch~=2.8.0` pin had held back. Fixes GHSA-63cw-57p8-fm3p
  (CVE-2026-24747: code execution when loading a crafted checkpoint),
  GHSA-qfhq-4f3w-5fph, GHSA-vgrw-7cvw-pwgx and GHSA-rrmf-rvhw-rf47 (memory
  corruption in `torch.lstm_cell`, `unpack_sequence` and `torch.jit.script`;
  the last one is fixed only from 2.13) and PYSEC-2025-203, -204 and -206
  (`torch.linalg.lu`, `rot90`/`randn_like`, `nan_to_num`). The worker loads
  only the models it downloads from their usual sources and compiles no
  TorchScript. No advisory is known for torch 2.15.0. torch's own
  dependencies now come from PyPI rather than from the PyTorch index, whose
  copy of setuptools (78.1.0, GHSA-5rjg-fvgr-3xxf: path traversal in
  `PackageIndex.download`) the image carried; it now gets the current
  setuptools.
- Bundled Keycloak 26.8.0 → 26.8.2: 26.8.1 and 26.8.2 fix more than 50
  CVEs, among them a stored XSS on the login page (CVE-2026-107889), session
  takeover through an injected `id_token_hint` on logout (CVE-2026-107124),
  account takeover through an authentication race (CVE-2026-103112), the
  missing audience check of the Admin REST API (CVE-2026-19688) and
  unauthenticated denial of service through the theme gzip cache
  (CVE-2026-110932) and the SAML endpoints.
- Images with security fixes: PostgreSQL 17.12 (CVE-2026-6460,
  CVE-2026-116306 and further server and `pg_restore` fixes), Prometheus
  3.13.5 (Go `net/http`, `crypto/tls` and HTTP/2 fixes; distrusts the
  compromised eMudhra/Comodo roots), Caddy 2.11.9 (among the 2.11.8 and
  2.11.9 fixes: hosts with dot segments or slashes are rejected, the `file`
  matcher behind the SPA's `try_files` no longer resolves `/x/./` to the file
  `x`, and hop-by-hop headers are stripped from 1xx responses; most of the
  rest concerns the FastCGI transport, which Skriptor does not use) and Redis
  7.4.12 (a cluster-bus overflow; Skriptor runs a single node).
- The frontend image applies Alpine security updates at build time
  (`apk upgrade`), like the backend image does for Debian; it no longer waits
  for a rebuilt upstream image (busybox, OpenSSL).
- The OS security updates of a build no longer stay frozen in the build
  cache: the `apt-get upgrade`/`apk upgrade` layer of the api, worker,
  frontend and backup images depends on the new build argument
  `OS_UPGRADE_CACHE_BUST`. CI sets it per run, so each run upgrades again and
  Trivy scans today's packages instead of a layer cached since the first
  build; it keeps a GitHub Actions build cache only for the frontend image,
  whose node build stage comes before that layer (the other images' layers
  could never be reused). Compose passes `OS_UPGRADE_CACHE_BUST` from `.env` (default `0`: the
  build cache as before); to get fresh updates on a server, set a new value
  there, e.g. the date, keep it and rebuild (docs/OPERATIONS.md,
  "Security updates on rebuild"). `docker compose build --no-cache` works
  too.
- Argon2id hashing and verification in requests (login, password change,
  disabling 2FA) runs in a worker thread, at most two at a time. A burst of
  logins no longer stalls every other request on the API's single event loop
  (each run used to block it for 0.1-0.3 s), and hashing memory stays bounded
  at 128 MiB. The unknown-account login path still pays the same cost.
- Key separation: the CSRF token HMAC and the encryption of stored TOTP
  secrets now use separate keys, derived from `app_secret_key` with
  HKDF-SHA256 (`app/security/keys.py`). Before, the CSRF HMAC used
  `app_secret_key` itself and the TOTP key was its SHA-256 hash; HMAC hashes
  keys longer than 64 bytes, so with such a key both used the same key
  material. Database migration `0002` re-encrypts the stored TOTP secrets (data
  only, no schema change), and the app still reads secrets under the old key.
  Sessions created before the update keep their CSRF token until they expire
  (at most 24 hours): nobody has to sign in or set up 2FA again. To roll back,
  run `docker compose run --rm migrate alembic downgrade 0001` with the new
  image first; sessions created after the update then need a new sign-in.
- Login: a disabled local account answers even the correct password like a
  wrong one (`401` "E-Mail oder Passwort ungültig", counted on the lockout, no
  per-IP refund, no 2FA prompt) instead of `403` "Konto deaktiviert", so the
  response no longer confirms the password; the audit log records
  `reason: disabled`. A hash with outdated Argon2 parameters is upgraded only
  after a complete login, so a later rejection never pays for a second hash.
- Failed logins no longer stay in memory: the login raised one shared `401`
  exception object, whose traceback collected the frames of every failed
  attempt (request body with the entered password included) for the lifetime
  of the process; each rejection now raises a fresh exception.
- The same for the guards on every protected route: missing or expired
  session (`401`), missing role, failed CSRF check and pending password change
  (`403`) each re-raised one shared exception object, whose traceback kept the
  frames of every rejected request (session id and session data with the CSRF
  secret included) and grew with each rejection. They now raise a fresh
  exception per request.
- A successful login (local or SSO) revokes the session whose cookie the
  browser sent along, so an older or leaked copy of that session id stops
  working.
- CSRF token, OIDC `state` and TOTP code are compared as bytes: non-ASCII
  input is now rejected (`403`, `/login?error=state`, `401`) instead of failing
  with HTTP 500. Login TOTP codes are NFKC-normalised like pyotp's `verify()`.
- Request validation errors (`422`) no longer return the submitted input: each
  error lists only `type`, `loc` and `msg`. FastAPI's default also sent
  `input` and `ctx`, and for a missing field `input` was the whole JSON body,
  password included. A JSON string with a lone surrogate (`"\ud800"`) now gets
  `422` instead of HTTP 500 (the default response could not be encoded as
  UTF-8). The message for unknown `output_formats` names the allowed formats
  instead of repeating the submitted ones.
- Password and TOTP checks inside a session (change password, enable and
  disable 2FA) obey the login limits: they use the per-IP login budget
  (refunded once the password or code is proven), every failure counts on the
  per-account lockout, a locked account gets `429`, and failures are audited
  as `reauth_failure`.
- **TOTP codes are single-use on every path:** enabling and disabling 2FA now
  spend the code like the login does, so a code used there can no longer be
  replayed at login within its acceptance window (about 90 s), and vice versa.
  The check-and-mark in Redis is a single atomic step, so parallel requests
  with the same code can no longer both pass.
- **Enabling 2FA requires the password:** `POST /api/auth/totp/enable` now
  takes `password` in addition to `code` (disabling already did), so a
  hijacked session alone cannot bind an attacker's authenticator. The account
  page asks for it; reload open tabs after the update.
- **Hugging Face token and SMTP password reach only the services that use
  them, and work as Docker secrets:** an empty environment variable now counts
  as unset (`env_ignore_empty`), so `secrets/hf_token` and the new
  `secrets/smtp_password` take effect when `HF_TOKEN`/`SMTP_PASSWORD` in `.env`
  are empty; a non-empty `.env` value still wins. Before, Compose always set
  both variables (empty if unset), which hid the secret files, and passed them
  to every backend service. Now the token reaches only the workers, the SMTP
  password the workers and the API (approval mails in pilot mode); `migrate`
  and `maintenance` get neither. Instead of the token the API gets the switch
  `DIARIZATION_ENABLED` (derived from `HF_TOKEN`; set it to `true` when the
  token is in `secrets/hf_token`, `false` hides diarization in the UI).
  **Upgrade:** `secrets/smtp_password` must exist before `api` and the workers
  start (step 2 of "Upgrading from 0.2.0"); rebuild the images together with
  the new `docker-compose.yml`, since an older API image does not know
  `DIARIZATION_ENABLED` and would hide diarization.
- **E-mail notifications verify the SMTP relay's certificate:** STARTTLS and
  implicit TLS (`SMTP_SSL=true`) now use `ssl.create_default_context()`
  (certificate chain to a CA in the image's system store, hostname checked
  against `SMTP_HOST`, TLS 1.2 or newer), for the completion mails of the
  workers and the approval mails of the API alike. Before, smtplib's default
  context checked neither, so anyone on the network path could intercept the
  connection and read `SMTP_USER`/`SMTP_PASSWORD` and the e-mails. A relay
  with a self-signed or private-CA certificate, or an `SMTP_HOST` that is not
  in its certificate (an IP address, an internal alias), is now refused: the
  worker logs `notification_failed` (the API `approval_notification_failed`)
  and the job or sign-in is unaffected (see docs/OPERATIONS.md,
  "E-mail notifications").
- **Fewer personal data in the audit log and in Redis.** Failed and locked
  logins, re-authentication failures and SSO provisioning record the e-mail
  address only as its pseudonymous reference `email_ref` (HMAC-SHA256 under
  its own HKDF subkey of `app_secret_key`), also for addresses that belong to
  no account. The login lockout counter is keyed the same way
  (`lockout:<email_ref>` instead of the address; Redis persists its keys).
  `python -m app.manage audit-ref --email … [--list]` (`make audit-ref
  EMAIL=…`) computes the reference and lists the audit rows for an
  investigation; `unlock --email` works as before. Database migration `0006`
  converts the addresses already stored in audit rows (data only, no row is
  deleted; the downgrade cannot restore them). Lockout counters under the
  former key expire within the lockout window.
- The audit log takes the client's `X-Request-ID` as `correlation_id` only if
  it was sent once and looks like an id (8-64 characters of
  `A-Za-z0-9._:-`, e.g. a UUID or W3C `traceparent`); before, any text was
  stored, cut to 64 characters. Otherwise the request gets a random UUID, so
  all audit events of one request share an id.
- **No access log with client IPs and URLs.** The API image starts uvicorn
  with `--no-access-log`, and the app mutes the `uvicorn.access` logger
  itself: it wrote the client IP and the full URL with its query string
  (object keys, OIDC `code`/`state`, export tokens) into container logs.
  Instead the API logs one `http_request` line per request with method, route
  template (e.g. `/api/jobs/{job_id}`), status and duration; health and
  metrics probes are not logged. The `audit` log line no longer carries the
  IP address, `bootstrap_admin_created` names the account id instead of the
  address, and `notification_sent` no longer names the recipient.
- **No personal data in SQL error logs.** Both database engines (and
  Alembic's) set `hide_parameters`: a logged SQL error no longer carries its
  bound parameters, which put e-mail addresses (login, the pseudonymisation of
  an erased account) and filenames (new jobs) into container logs. A failed
  erasure after a job's end logs the error type only. The worker starts ffmpeg
  with `-hide_banner -loglevel error`, so a decoding error no longer logs the
  recording's metadata (title, artist, comments, location, device).
- **Telemetry of the ML stack is off.** pyannote.audio 4.0.7 sends usage
  metrics (model and pipeline loads; per diarization the audio duration and
  the speaker counts) to `otel.pyannote.ai` unless
  `PYANNOTE_METRICS_ENABLED` says otherwise. Both workers now set
  `PYANNOTE_METRICS_ENABLED=false`, `OTEL_SDK_DISABLED=true`,
  `HF_HUB_DISABLE_TELEMETRY=1` and `DO_NOT_TRACK=1` (compose, and as code
  defaults for workers started otherwise; an explicit value wins).
  `Dockerfile.gpu` is unchanged.
- **Caddy logs without secrets:** both Caddyfiles give Caddy's default logger
  a filter that cuts query strings to `?REDACTED`, drops request and response
  headers and shortens client IPs to `/24` (IPv4) and `/48` (IPv6)
  (`CADDY_LOG_IPV4_PREFIX`/`CADDY_LOG_IPV6_PREFIX`; `32`/`128` keep the full
  address). Caddy wrote no access log before, but its error lines (a `502`,
  for example) carried the full URL, with the OIDC `code`/`state` or a
  presigned S3 signature, and every request header, the CSRF token included.
  Every site now also writes an access log, one JSON line per request through
  the same filter. `scripts/test-caddy-log-redaction.sh` checks both
  Caddyfiles in CI.
- The Redis healthcheck passes the password in `REDISCLI_AUTH` instead of
  `redis-cli -a`, so it no longer shows up in the host's process list every
  10 seconds.
- SSO accounts: `email_verified` now describes the stored address and is true
  only while that address is the one the IdP currently reports as verified.
  Before, it copied the last `email_verified` claim, even when the account kept
  a different address: when the new verified address belongs to another
  account (now logged as `oidc_email_not_synced`), or when the claim carried no
  address and the account got the `<sub>@sso.local` placeholder. Completion
  e-mails and the approval mails of pilot mode go only to verified addresses,
  so they can no longer reach an address the IdP no longer confirms for that
  account. Existing accounts are corrected on their next SSO login; no
  migration.
- **MinIO service user instead of the root credentials:** api, migrate,
  maintenance and the workers use a service user that `minio-init` creates
  with the policy `skriptor-app`: objects in the uploads and transcripts
  buckets and their lifecycle rules (which the maintenance service manages),
  no admin API, no other buckets, no creating or deleting buckets. Only
  `minio` and `minio-init` mount the root credentials, and presigned URLs
  carry the service user's access key ID. The API no longer tries to create a
  missing bucket at upload; it logs `bucket_missing` with a pointer to
  `minio-init`. **Upgrade:** the new secret files
  `secrets/minio_app_access_key` and `secrets/minio_app_secret_key` must exist
  (step 2 of "Upgrading from 0.2.0"); Compose refuses to start without them.
  If you deploy with extra Compose files, check that none of them mounts
  `minio_access_key`/`minio_secret_key` into api, maintenance or the workers
  again (docs/OPERATIONS.md, "Secrets").
- `minio-init` stops on any error, so api, maintenance and the workers no
  longer start against a half-configured MinIO (see `docker compose logs
  minio-init`). Waiting for MinIO now gives up after about 2 minutes and shows
  why mc failed (for example root keys that do not match the data volume)
  instead of looping silently. It also stops instead of enabling a service
  user an operator disabled, and for a service user that holds more than
  `skriptor-app` (extra policies or groups). Root and service-user keys reach
  mc on stdin, not on the command line.
- Multihost: the S3 site answers `403` for `/minio/*`, MinIO's admin, health
  and metrics API (`scripts/test-s3-minio-block.sh` checks it in CI).
- Multihost: the S3 site also refuses the requests that trigger MinIO
  advisories without a fixed release, following the workarounds in the
  advisories: uploads with `X-Amz-Content-Sha256:
  STREAMING-UNSIGNED-PAYLOAD-TRAILER` (as header or query parameter), which
  let anyone who knows an access key ID write objects; every presigned URL
  carries the service user's key ID (GHSA-9c4q-hq6p-c237,
  GHSA-hv4r-mvr4-25vw), and S3 Select requests (`?select`, `?select-type`;
  GHSA-h749-fxx7-pwpg). Caddy also drops every `X-Minio-*` request header
  before MinIO sees it, among them the replication headers that set
  server-side encryption metadata (GHSA-3rh2-v3gr-35p9). The browser's
  presigned GET and PUT requests use none of these.
  `scripts/test-s3-minio-block.sh` covers the new rules.
- **MinIO from Alpine's package of the last community release:** MinIO's
  project is archived and its images `minio/minio` and `minio/mc` can no
  longer be pulled, so a new installation could not start the stack. The
  stack now builds `skriptor/minio` (`minio/Dockerfile`, Alpine 3.24.4 with
  `apk upgrade`) from Alpine's unmodified packages `minio`
  RELEASE.2025-10-15T17-29-55Z (was RELEASE.2025-09-07T16-13-09Z) and
  `minio-client` (`mcli`, linked as `mc`), for `minio` and `minio-init`
  alike. This fixes GHSA-jjjj-jwhf-8rgr (CVE-2025-62506, high: privilege
  escalation through session policies). The advisories without a fixed
  release stay open (docs/SECURITY.md, "MinIO without upstream"; the S3 site
  refuses the requests that trigger them, see above). The data volume is
  taken over as it is (checked in both directions with the old image); the
  healthcheck now uses busybox `wget`. CI scans the image with Trivy as a
  blocking gate, Dependabot watches its base image, and the real-MinIO tests
  build it like Compose does (they used to pull `minio/minio`, which failed
  in CI). Trivy does not report the Go modules of programs that an Alpine
  package installs; docs/SECURITY.md lists the known ones.
- **Container hardening for every service:** all services run with
  `no-new-privileges` and `cap_drop: ALL`; images that start as root get back
  only what their entrypoint needs (Caddy `NET_BIND_SERVICE`; Postgres,
  Keycloak-DB and Redis the rights to check their data directory and switch
  user; `pg-backup` `DAC_OVERRIDE`). Redis no longer runs as root: it now
  starts through the image entrypoint, which switches to the `redis` user and
  takes over the root-owned files in `/data` once. Every service except
  Keycloak gets a read-only root filesystem, the GPU worker included
  (`WORKER_GPU_READ_ONLY=false` switches it back for a host whose NVIDIA
  runtime cannot start read-only containers). The long-running infrastructure
  services get fixed PID limits. MinIO refuses to start with empty or
  unreadable credentials instead of falling back to its well-known default
  credentials. Caddy no longer tries to install its internal CA into its own
  container's trust store (`skip_install_trust`). `secrets/*` must stay `0644`
  and `redis/redis.conf` world-readable (otherwise Redis stops with "can't
  open config file"; `chmod 644 redis/redis.conf`); before updating a GPU
  host, test the read-only worker as described in docs/OPERATIONS.md
  "Container hardening".
- The SSO callback now really deletes the login's state cookie in multi-host
  mode: browsers ignore a `__Host-` cookie without `Secure`, and the deletion
  lacked it, so `__Host-oidc_state` stayed for up to 10 minutes (harmless, the
  state itself was already single-use). Subpath installs (`wx_oidc_state`) were
  not affected.
- Bundled Keycloak realm: the `skriptor` client no longer uses *Full Scope
  Allowed*, which Keycloak 26.8 deprecates (it logs a warning for every token
  issued to such a client). Explicit scope mappings for the realm roles
  `skriptor-admin` and `skriptor-user` replace it, so access tokens carry only
  these two realm roles instead of every role of the user (`offline_access`,
  `default-roles-skriptor`, the `account` client roles). Role assignment in
  Skriptor is unchanged. `--import-realm` never updates an existing realm:
  switch it once with the `kcadm.sh` block in docs/OPERATIONS.md ("Hardening
  the bundled Keycloak"). If `OIDC_ADMIN_ROLES` or `OIDC_REQUIRED_ROLES` name
  other realm roles, add them to that block first: SSO admins would lose the
  admin role at their next login, and sign-ins that need a required role
  would be refused.
- **Compose never pulls Skriptor's own images:** every service with a
  `skriptor/*` image (`migrate`, `api`, `maintenance`, `worker`, `worker-gpu`,
  `frontend` and, with the `backup` profile, `pg-backup`) sets
  `pull_policy: build`. Their names resolve to the `skriptor` namespace on
  Docker Hub, which this project does not own; `docker compose pull`, and `up`
  without `--build` while an image was missing locally, would fetch an image
  of that name from there and run it with the stack's secrets. `docker compose
  pull` now skips these services, and every `docker compose up`/`run` rebuilds
  them as `--build` (and `make up`) always did, usually from the build cache.
  `--no-build` starts the existing images without building, as the rollback
  in docs/OPERATIONS.md does; `--pull always` without `--build` overrides the
  policy, so do not use it (docs/OPERATIONS.md, "Image pinning"). The bundled
  Keycloak has no image name and is never pulled either.
- The BuildKit frontend that parses `backend/Dockerfile` is pinned by digest
  and moves from the `1.9` tag to 1.29.0
  (`# syntax=docker/dockerfile:1.29.0@sha256:…`), like the base images; it is
  bumped by hand, Dependabot does not read that line. The Dockerfile builds
  unchanged and without build-check warnings.
- The CI image-pin check (now `scripts/check-image-pins.py`, unit-tested)
  no longer passes image names without tag or registry (`FROM redis`,
  `image: redis`) as build stages: only a name an earlier `FROM … AS` declares
  is a stage. It also checks the `# syntax=` frontend, `COPY --from` and
  `RUN --mount=…,from=…` sources and ARG-templated `FROM` lines, and exempts
  only compose images that a compose service builds itself instead of every
  `skriptor/*` name.
- CI: actions/setup-python 7.0.0 → 7.1.0, actions/setup-node 7.0.0 → 7.1.0
  and astral-sh/setup-uv 10.3.0 → 10.4.0 (pinned by commit SHA), uv 0.13.0 →
  0.13.10 (GHSA-vjvj-3m3f-fgmm, a ZIP parsing differential; its checksum is
  passed explicitly, as setup-uv 10.4.0 predates the release) and the Trivy
  CLI of the image scan 0.76.0 → 0.77.0 (0.76.2 was rebuilt on fixed Alpine
  with Go module fixes; 0.77.0 is a feature and bug-fix release, among them
  Alpine's fuzzy-dependency matching; no advisory concerns 0.76.2). Releases
  younger than the 7-day Dependabot cooldown are not taken yet.
- CI audits the GPU worker's lock as well: pip-audit runs on
  `backend/requirements-gpu.lock` next to `backend/requirements.lock`, and the
  backend job checks that each of its hashes belongs to that release on PyPI
  (CI cannot build the GPU image, so a wrong hash would otherwise show only
  on the GPU host). Dependabot does not read either lock. `npm audit` now
  covers the whole frontend tree, dev dependencies included, and fails from
  `moderate` on (before: runtime dependencies, from `high`), as Dependabot
  raises alerts for both.
- The integration tests' throwaway PostgreSQL and Redis containers publish
  their ports on `127.0.0.1` only and get random passwords per test session.
  Before, testcontainers published them on every interface of the
  developer's machine, PostgreSQL with a password from the repository and
  Redis without one, so anyone on the same network could reach the test
  databases while a test run lasted.
- CI: every job has a time limit (10 to 45 minutes instead of GitHub's
  default of 6 hours), and a new push to a pull request cancels that pull
  request's older run. Runs on `main`, the weekly run and manual runs are
  never cancelled. Once the repository is public, a pull request from a fork
  can no longer hold runners for hours or pile up runs. A unit test
  (`backend/tests/test_ci_workflow.py`) guards these settings together with
  the read-only token, the commit-pinned actions and the checkouts without
  stored credentials.
- CI: the Caddyfiles are validated against the unpinned `caddy:2-alpine`
  only in the weekly and manual runs, as an early warning before
  Dependabot's bump of the pin; pushes and pull requests use only the
  digest-pinned Caddy from `docker-compose.yml`. That tag was the one
  third-party image CI ran without a digest, also for pull requests from
  forks, and it skipped the 7-day cooldown.
- CI: the BuildKit daemon that builds and caches the images in the `images`
  job is pinned by digest (`moby/buildkit:v0.35.1@sha256:…`, the version the
  floating `buildx-stable-1` tag points to today) instead of following that
  tag. Dependabot does not read the line; it is bumped by hand like the
  BuildKit frontend (docs/OPERATIONS.md, "Image pinning").
- CI: the Trivy CLI of the image scan is downloaded from its release and
  checked against a pinned SHA-256, as gitleaks is; trivy-action's own
  installer (`setup-trivy`) compared it only with the checksums file of the
  same release. The scan also takes neither the binary nor the vulnerability
  database from the GitHub Actions cache any more (`cache: false`): code that
  ran in an earlier job on `main` could have planted an entry there, which
  later runs, pull requests included, would have restored unchecked. Each
  matrix job now downloads the database afresh. Dependabot does not track the
  CLI version: change version and checksum together.
- CI installs its Python tools only from hash locks, as wheels. The backend
  job used to upgrade pip to whatever was newest and to install the dev tools
  with `pip install ".[dev]"`, which pinned ruff, pytest, pytest-asyncio and
  testcontainers but resolved everything they pull in (pluggy, docker,
  requests, …) and the setuptools build backend at run time, unhashed; the
  audit job installed pip-audit's whole tree the same way. Code from such a
  package could fake test and audit results or, on `main`, poison the Actions
  cache. The new `backend/requirements-dev.lock` is `requirements.lock` plus
  the `[dev]` extra (`make lock` writes both; the project itself is no longer
  installed, the tests import `app/` from `backend/`), pip-audit comes from
  `ci/requirements-audit.txt` (`make lock-ci`, only releases at least 7 days
  old; CI rejects a younger pin). A new job `locks` checks every lock (only
  pins, hashes and comments, pins in sync with their sources, hashes published
  on PyPI) before any job that installs from one starts; branch protection has
  to require it too, since GitHub reports a skipped job as successful.
  Dependabot proposes updates for `ci/` but re-compiles the lock with
  pip-compile: run `make lock-ci` on its branch. Developers install with `pip
  install --require-hashes -r requirements-dev.lock` (CONTRIBUTING.md).

### Added

- **French interface**: the web interface speaks French as a third language
  (`frontend/src/i18n/fr.yaml`), chosen in the language select or from a
  French browser; a test keeps the keys and placeholders of all three
  language files in step.
- **Test coverage in CI**: the backend job runs the suite under coverage.py
  7.18.0 (`coverage run -m pytest`, line and branch coverage of `app/`, new
  dev dependency in `backend/requirements-dev.lock`), the frontend job under
  Vitest's v8 provider (`npm run test:coverage`, `@vitest/coverage-v8`
  5.1.2). Both print the uncovered lines of every file and fail below 98 %
  (backend, lines and branches together) or below 95 % of lines or of
  branches (frontend). New tests for the worker, the admin, jobs, storage,
  privacy, auth, security and CLI code and for every page and provider of the
  SPA bring both to 100 % of lines (backend branches 100 %, frontend
  branches 99 %); they assert behaviour, checked with mutation probes, and
  fake only whisperx and torch, so no line needs a GPU to be tested.
  CONTRIBUTING.md ("Coverage") describes the rules: tests assert behaviour,
  and only code that needs a GPU or a model may be excluded, with the reason
  at the line.
- **Pilot mode** (T88; off by default, `PILOT_MODE` seeds the switch, admins
  change it at runtime in the new "Pilotbetrieb" card of the admin area or with
  `PUT /api/admin/settings`). While it is on, an SSO identity signing in for
  the first time gets an account with `approval_status: pending`: it can sign
  in and sees a waiting page with the support address from
  `BRAND_SUPPORT_EMAIL`; every API call with a session except
  `GET /api/auth/me`, `GET /api/auth/csrf` and `POST /api/auth/logout`
  answers `403` with `{"detail": "pending_approval"}` (header
  `X-Reason: pending-approval`). Accounts that existed before, accounts
  created while pilot mode is off, local accounts and SSO accounts with an
  `OIDC_ADMIN_ROLES` role are never pending; a waiting account that gets the
  admin role at the identity provider is approved at its next sign-in.
  Admins see the number of waiting accounts in the user management and on the
  "Administration" menu entry, filter to them, and approve ("Freigeben") or
  reject ("Ablehnen" = disable and sign out) them:
  `POST /api/admin/users/{id}/approve` and `…/reject`,
  `GET /api/admin/users?approval=pending`,
  `GET /api/admin/users/pending-count`, on the command line
  `python -m app.manage approve --email …` (`make approve EMAIL=…`). Audit
  events `user_approved` and `user_rejected` (account id and `via` only), in
  the same transaction as the change. An account being erased can be neither
  approved nor rejected, and a rejected account can be enabled again only by
  approving it (`PATCH` with `disabled: false` answers `409`). With SMTP
  configured, the admins get an e-mail about a new request (number of open
  requests and a link, no name or address), at most one every 10 minutes;
  only a mail that went out starts the 10 minutes (no admin with a confirmed
  address yet, nobody waiting any more or an SMTP error leave the next request
  free to mail). `user_created` of a waiting account carries
  `approval: pending`; `create-admin` also approves the account it promotes.
  No database migration: the column came with `0003`.
- `OIDC_REQUIRED_ROLES` (comma-separated, default empty = off): an SSO
  sign-in needs one of these roles or an `OIDC_ADMIN_ROLES` role, counted
  like the admin roles (realm roles and roles of `OIDC_CLIENT_ID`).
  Otherwise the callback redirects to `/login?error=role` before an account
  is created or synced and before a session exists, and audits
  `login_failure` with `reason: role_missing`. The roles are checked again
  at every token refresh: a session whose role was taken away ends there.
- Runtime settings for retention and pilot mode (the maintenance service below
  applies the retention settings; pilot mode is described below). Database
  migration `0003` adds the one-row table `runtime_settings`, seeded once
  from the new `RETENTION_*` and `PILOT_MODE` variables (documented in
  `.env.example` and docs/OPERATIONS.md, "Retention & pilot mode"), the
  table `retention_runs`, `users.last_activity_at` (existing accounts get
  the time of the migration), `users.deletion_requested_at`,
  `users.notify_on_completion`, `users.approval_status` (existing accounts:
  `approved`), `jobs.media_purged_at`, `jobs.artifacts_purged_at` and an
  index on `jobs.finished_at`. It deletes nothing and changes no existing
  value; for the way back see "Upgrading from 0.2.0". Admins read and change
  the settings with `GET`/`PUT /api/admin/settings`,
  `POST /api/admin/settings/retention/activate` and `…/retention/reset`;
  changes are audited as `retention_policy_changed` (old and new values
  only) and `pilot_mode_changed`. Contradictory periods are refused by the
  API (`422`), the database and, in the environment, at startup.
- Retention modes `off`, `dry_run` (alias `preview`: count only) and `on`.
  An unset `RETENTION_MODE` means `dry_run`. On an installation that
  already has accounts when it is updated, retention stays in preview until
  an admin activates it, also with `RETENTION_LOCKED=true` and
  `RETENTION_MODE=on`; resetting to the environment values never switches
  deletion on.
- Sign-ins record `last_activity_at`. SSO sign-ins now also set
  `last_login_at`, which only password sign-ins did before.
- Accounts marked for deletion (`deletion_requested_at`) cannot sign in
  (password or SSO), lose open sessions on their next request, and can be
  neither enabled, changed nor promoted (`PATCH /api/admin/users/…` answers
  `409`, `create-admin` refuses).
- **Deleting an account now erases its data.** `DELETE /api/admin/users/{id}`
  used to remove only the database row: the account's files and transcripts
  stayed in MinIO, its running jobs went on, its lockout counters stayed in
  Redis, its IP addresses and e-mail addresses stayed in the audit log, and
  the deletion itself was not audited. It now works in two phases
  (`app/privacy/erasure.py`, docs/OPERATIONS.md, "Deleting accounts"). Phase 1
  locks the account (disabled, `deletion_requested_at`), cancels its waiting
  jobs, sets the cancel flag of running ones and ends its sessions. Phase 2
  runs once no job of the account is running any more (a job "running" for
  longer than the hard task time limit plus one hour has no worker left and
  does not hold it up): it deletes `uploads/<id>/` and `transcripts/<id>/`
  in object storage first, then, in one transaction, strips IP address, user
  agent, request id and e-mail address (or e-mail reference) from the
  account's audit rows (also rows without an actor that carry its current or
  an earlier address; the events themselves stay), deletes the account with
  its jobs and writes `user_deleted`; last, its lockout, hourly and TOTP
  counters leave Redis. Both phases are audited (`user_deletion_requested`,
  `user_deleted`) without the e-mail address and run in every retention mode.
  When the last running job ends, the worker finishes the erasure itself
  (after deleting its copy of the recording);
  `python -m app.manage finish-erasures` (`make finish-erasures`) finishes
  every pending erasure that can be finished, and `list-users` marks them as
  `deletion-pending`. The last enabled admin cannot be deleted, also not by
  two admins deleting each other at the same moment. Database migration
  `0004` adds `users.deletion_requested_by` (`admin`, `self` or `retention`);
  `alembic downgrade 0003` removes it again.
- User management shows accounts being deleted ("Löschung läuft") without the
  buttons that would change them, offers to retry the deletion, and the delete
  confirmation names what is deleted and, for SSO accounts, that the identity
  provider account remains (the next SSO sign-in creates a new, empty
  account).
- **Retention runs in a new always-on service `maintenance`** (same image as
  the API, `python -m app.maintenance`, no profile, `data` network only,
  256 MB by default via `MAINTENANCE_MEM_LIMIT`, healthcheck on a heartbeat
  file). It runs right after it starts and then every
  `RETENTION_INTERVAL_SECONDS` (default 3600), takes `RETENTION_BATCH_SIZE`
  rows or objects per batch (default 200), and ends a run after its current
  item once 10 minutes have passed or on `SIGTERM` (the next run continues
  there). A Postgres advisory lock keeps it and the CLI from running at the
  same time. A run (`app/privacy/retention.py`):
  - in every mode: fails jobs that no worker will finish (`pending` for over
    an hour, `queued` for over 7 days, `running` for over the hard task time
    limit plus an hour, or unfinished longer than 7 days plus three times that
    limit) with a German message for the owner; finishes pending account
    erasures; removes objects older than 24 hours under
    `uploads/<user>/<upload>/` and `transcripts/<user>/<job>/` that no job
    needs any more (account or job deleted, upload never used for a job, or
    written again after retention deleted the media or transcripts). Such
    objects are held back instead (a run error, `orphan_*_held`) while the
    database has no account or no job, or when more than 20 % of a bucket's
    objects (and at least 20) have no job, as after a lost `pgdata` or a
    restored older dump; `retention run --force-orphans` (`make retention-run
    FORCE_ORPHANS=1`) deletes them once the database is known to be right;
  - in mode `on` (only counts in `dry_run`, skipped in `off`): erases accounts
    without a sign-in for `inactive_account_days` (never admins or disabled
    accounts), deletes audit rows after `audit_days` and strips IP address,
    user agent and request id after `audit_network_days`, clears TOTP secrets
    not confirmed within a day, deletes source media 10 minutes after the job
    ended (or `media_max_days` after the job was created), transcripts with the
    filename after `transcript_days` and job entries after `job_days` /
    `failed_job_days`;
  - never touches data of an unfinished job, deletes objects before the
    database rows (a storage error keeps the row and counts as an error; the
    next run retries), and records counts and fixed English error strings
    only in `retention_runs` (runs that changed nothing are kept 7 days, the
    others at least 90 days or as long as the audit log) and, when it changed
    something or failed, in the audit event `retention_run`.
  `python -m app.manage retention preview` (`make retention-preview`) counts
  what the configured periods would delete; `python -m app.manage retention run
  [--dry-run]` (`make retention-run [DRY_RUN=1]`) runs now. Database migration
  `0005` adds `users.totp_setup_at` (existing unconfirmed TOTP secrets get the
  time of the migration) and an index on `jobs.input_key`; `alembic downgrade
  0004` removes both. See docs/OPERATIONS.md, "Maintenance service & deletion
  runs".
- Observability: `/api/metrics` exports every job status (0 when there is
  none), the age of the oldest waiting and running job, the hard time limit
  per job, the broker queue length and unacknowledged messages, and a
  request-duration histogram labelled by route template (never the raw path)
  and status class. Prometheus (profile `observability`) loads alert rules
  from `observability/alerts.yml`: API not scrapable, many 5xx responses,
  jobs waiting while none runs, waiting jobs without a broker message,
  running jobs without a worker (`whisperx_jobs_stuck`, see "Stuck jobs are
  detected" below) and a job running past the hard time limit. The rules have
  promtool unit tests, which CI runs in the pinned Prometheus image together
  with `promtool check config`. No Alertmanager ships with the stack; see
  docs/OPERATIONS.md.
- `python -m app.manage reset-totp --email …` and `make reset-totp` switch
  off 2FA for a local account whose authenticator is lost (audit event
  `totp_disabled` with `via: cli`); the user then signs in with the password
  and can set up 2FA again.
- The SSO callback refuses accounts an admin disabled: no session is created,
  role and e-mail are not synced from the IdP, the attempt is audited as
  `login_failure` (reason `disabled`) instead of `oidc_login`, and the login
  page explains the refusal (`/login?error=disabled`). Before, the callback
  created a session that only the next request rejected with `401`.
- **Retention in the admin area** ("Aufbewahrung & Löschung" under
  Administration): mode and periods with the same rules as the API checked
  while typing, a preview of what a run would delete now with the form's
  (also unsaved) values, "Jetzt ausführen", the run history and the state of
  the bucket lifecycle rules; read-only with `RETENTION_LOCKED=true`, and an
  "activate" banner while the upgrade preview is pending. Before deletion is
  switched on, or a period is shortened while it is on, the card shows what
  the next run deletes and asks for confirmation. The form, the run history
  and the preview use the phone layout (one column, one card per run). New
  admin endpoints (admin session, CSRF for `POST`):
  `POST /api/admin/settings/retention/preview` (counts per step as if the
  mode were `on`, plus at most 50 accounts the inactivity period would erase,
  with e-mail address, in the response only), `POST …/retention/run` (`202`;
  the maintenance service starts the run at its next poll, audited as
  `retention_run_requested`), `GET …/retention/runs` and
  `GET …/retention/lifecycle` (read from MinIO now). None of them deletes
  anything.
- **Users see when their data is deleted** (only while retention is active,
  mode `on`): the job list shows "gelöscht ab …" under the creation date, the
  job page shows until when results are available, from when the entry is
  deleted and when the source recording was deleted, and once retention
  deleted the results it says so instead of offering downloads. The account
  page summarises the periods in plain words and, with an inactivity period,
  from when the account would be erased without a sign-in. The dates are lower
  bounds (the first run after them deletes) and follow the current settings.
  API: jobs carry `media_purged_at`, `artifacts_purged_at`,
  `artifacts_expire_at` and `expires_at`; `GET /api/auth/me` carries
  `notify_on_completion` and `inactive_deletion_after`; the admin user list
  carries `inactive_deletion_at`; the new public `GET /api/privacy/policy`
  returns the effective periods (`active` is true only in mode `on`) and
  whether completion e-mails are configured.
- **Users can delete their own account** on the account page ("Konto
  löschen", `DELETE /api/account`; decision D9). Final and without a grace
  period, through the same two-phase erasure as the admin deletion
  (`deletion_requested_by: self`). It asks for the account's e-mail address
  as confirmation and a new authentication: local accounts give the
  password and, with 2FA on, a code
  (single-use, counted on the lockout and the per-IP login budget like the
  login; failures are audited as `reauth_failure`). SSO accounts need a sign-in
  at the identity provider at most 15 minutes old, judged by the ID token's
  `auth_time`, not by the age of the app session; otherwise the API answers
  `403` with `X-Reason: reauth-required` and the page sends the person through
  `GET /api/auth/oidc/login?reauth=1`, which asks the IdP for a new login
  (`prompt=login`, `max_age=0`). An IdP that silently reuses its session
  returns the old `auth_time`, so that does not count. The last enabled admin
  gets `409`. The answer is `200` (`status: deleted`) or `202` (`status:
  pending`, a job is still running); both end every session, clear the
  cookies and, for SSO, carry the IdP logout URL. The dialog suggests
  exporting first and, for SSO accounts, says that the IdP account remains.
  SSO sessions now store the ID token's `auth_time`; `GET /api/auth/me`
  carries `reauth_until`.
- **Data export (Art. 15/20)** on the account page ("Daten exportieren") and,
  for admins, per account in the user management (also for disabled accounts
  and accounts being deleted, which cannot sign in). A ZIP archive with
  `account.json`, `jobs.json`, the stored transcripts, `audit_events.json`
  (the audit rows the account caused, with IP address and user agent),
  `account_events.json` (admin actions on the account and admins' reads of
  its transcripts, without the admin's identity) and a German/English
  `README.txt`. It never contains the password
  hash, the TOTP secret, source media or other accounts' data. Failed sign-ins
  and lockouts are exported without IP address, user agent and request id
  (`network_data_withheld`), since whoever typed the e-mail address may have
  been someone else. Missing or unreadable transcripts are listed instead of
  failing the export. The archive is built while it is sent (no temporary
  file). Two steps, so a link on another site cannot trigger an export: `POST
  /api/account/export` (or `POST /api/admin/users/{id}/export`; session and
  CSRF token) issues a single-use link valid for 60 seconds, which the browser
  then downloads. Limits: 5 exports per hour per account, 30 per admin.
  Audited as `data_exported` with counts (and `target` for admins).
- Account creation is audited as `user_created` (`via`: `bootstrap`, `cli`
  or `oidc`, with the role). `create-admin` on an existing account audits the
  promotion, re-activation and new password (`role_changed`,
  `user_disabled`, `password_changed`, each with `via: cli`) in the same
  transaction.
- `foreign_artifact_accessed`: an admin's download of another account's
  transcript is audited with job, owner and format (in proxy mode when the
  file is streamed).
- `AUDIT_TRUNCATE_IP` (default `false`): store only the network of client
  IPs in audit rows (IPv4 /24, IPv6 /48) instead of the full address, which
  retention removes after `RETENTION_AUDIT_NETWORK_DAYS`.
- Completion e-mails can be switched off per account: a "Benachrichtigungen"
  card on the account page (shown only when SMTP is configured) and
  `PATCH /api/account/preferences` with `notify_on_completion`.
  `GET /api/privacy/policy` reports `notifications_include_filename`.
- The maintenance service asks Redis once a day to rewrite its append-only
  file (`BGREWRITEAOF`), so expired sessions, lockout counters and queue
  messages do not stay in the AOF until Redis' own size trigger.
- API and worker remove leftover temporary files at startup: proxy uploads in
  `UPLOAD_TMPDIR` older than 6 hours, the worker's downloads in `TMPDIR`
  older than the hard task time limit plus an hour (copies of recordings a
  killed process left behind).
- **Transparency links** (decision D15): `PRIVACY_URL` and `IMPRINT_URL`
  (default empty) link the operator's privacy notice and imprint on the login
  page, the pilot-mode waiting page and in the footer, opening in a new tab.
  Only absolute `http(s)` URLs and paths on this host are accepted; anything
  else (`javascript:`, `data:`, `//host`) stops the configuration from loading.
  `GET /api/branding` carries `privacy_url` and `imprint_url`. Next to them,
  the new public page "Aufbewahrungsfristen" (`/retention`, no sign-in needed)
  shows the configured retention periods in plain words, from
  `GET /api/privacy/policy`. Skriptor writes no legal text of its own.
- **Erasure journal** (decision D14, `app/privacy/journal.py`): a restored
  database dump brings back every account and job deleted after it was taken.
  Each deletion of an account (erasure phase 2), of a job by its owner or an
  admin, and of a job entry by retention now writes the UUID (no address, no
  filename) to the new table `erasure_journal` in the same transaction. The
  maintenance service appends new entries at every poll to
  `erasure-journal.jsonl` on the new volume `erasurejournal` (outside
  `pgdata`), and the backup service copies that file next to the backup sets
  every 5 minutes. `python -m app.manage erasure-journal export` writes the
  journal as JSON lines (`make erasure-export`, before a restore);
  `python -m app.manage erasure-journal replay [--file …] [--dry-run]`
  (`make erasure-replay [FILE=…] [DRY_RUN=1]`, in a one-off `maintenance`
  container, so the service and its runs stay stopped) merges the file and
  the exports into the table and deletes again every journaled account and
  job that exists: accounts through the two-phase erasure with
  `deletion_requested_by: restore`, jobs with their objects; audited as
  `erasure_replayed` (counts only). The replay never runs on its own, since
  a dump may be restored to undo a deletion (`python -m app.manage
  erasure-journal forget --id …`, `make erasure-forget ID=…`, takes one account
  or job out of table and file first); the maintenance service logs
  `erasure_journal_replay_needed` at its start and daily when journaled
  subjects exist. Entries are kept for the backup window plus 7 days
  (`ERASURE_JOURNAL_DAYS` overrides, `0` = automatic), in table and file. A
  set older than that (kept longer while a part keeps failing, or copied
  elsewhere) is not covered; `restore-probe` warns about it.
- `BACKUP_KEEP` (default 14): the number of backups of each kind the `backup`
  profile keeps, formerly 14 dumps. The app reads it with
  `BACKUP_INTERVAL_SECONDS` (both now in the shared backend environment): the
  admin card "Aufbewahrung & Löschung" shows how far back the backups reach
  and how long the journal remembers deletions, and warns when the backups
  outlive the audit log.
  `GET /api/admin/settings` carries `backup` (`keep`, `interval_seconds`,
  `window_days`, `journal_days`).
- `docs/PRIVACY.md`, a privacy guide for operators: data map with
  location, purpose, deletion and setting of every kind of personal data,
  outbound connections, retention and the residual copies outside it
  (backups, logs, Redis persistence, PostgreSQL WAL, identity provider,
  mailboxes), data-subject rights (what the app does and what stays manual),
  technical and organisational measures, and a checklist of points for the
  operator to check. It is not legal advice. The README has a new "Privacy"
  section that states only what the code does.
- Optional least-privilege database role (`POSTGRES_APP_USER`, off by
  default). When set, api, maintenance and the workers connect as that role,
  which may only read and write rows: no DDL, no `TRUNCATE`, no superuser
  powers such as `COPY … TO PROGRAM`, and they no longer receive the owner's
  password.
  `migrate` stays the owner and creates the role or resets its password and
  grants after every `alembic upgrade` (`app/db_roles.py`), also on existing
  volumes. `make secrets` now creates `secrets/postgres_app_password`.
  Without the variable nothing changes (docs/OPERATIONS.md).
- **Encrypted backups of all persistent data** (profile `backup`): each run
  writes one set into `./backups/` — the app database, the bundled Keycloak's
  database (`BACKUP_KEYCLOAK_DB=true`) and the `transcripts` bucket — and
  every file is encrypted with age to the public key(s) in
  `BACKUP_AGE_RECIPIENTS` while it is written, so no plaintext reaches the
  disk and the server never holds the private key. The `BACKUP_KEEP` (default
  14) newest files of each kind are kept, plus every file of the `BACKUP_KEEP`
  newest complete sets, so a part that keeps failing cannot rotate the last
  complete set out. The bucket is staged on a tmpfs (`/tmp`, memory) in the
  container for the run and removed after it, when the run is stopped, and
  with the container's stop after a hard kill. The copy of the erasure
  journal next to the sets (unencrypted, UUIDs only) is refreshed every 5
  minutes between runs and after each app-database dump.
  `skriptor-backup once` (via `docker compose exec pg-backup`) writes a set
  on demand, and the container turns `unhealthy` at the next health check
  after a failed run or when no run completed for two intervals (within an
  hour of its start Docker shows `starting` instead).
- `restore-probe` (`make restore-probe KEY=…`) decrypts a backup set and
  restores it into a throwaway PostgreSQL inside the backup container, then
  reports the Alembic revision, row counts, Keycloak realms and transcript
  files missing from the archive, and warns when the set is older than the
  erasure journal keeps deletions; the running stack is not touched.
- `IMAGE_TAG` tags all self-built images (`skriptor/api`, also used by
  `migrate` and `maintenance`, `skriptor/worker-cpu`, `skriptor/worker-gpu`,
  `skriptor/frontend`, `skriptor/backup`); unset, it is the release version
  as before. A build
  between releases (e.g. `main`) needs its own tag in `.env`, such as
  `<version>-<short commit>`, or it overwrites the images of the release it is
  based on. With a new tag per update the previous images stay, so a rollback
  sets the old tag again and runs `docker compose up -d --no-build`, without
  rebuilding the GPU image. docs/OPERATIONS.md, "Updates & rollback", covers
  the update (worker drained first; unencrypted dumps of the app and
  Keycloak databases in the new, gitignored `backups-pre-update/`, outside
  `./backups` and its rotation), the rollback (Alembic downgrade or app dump
  followed by the erasure-journal replay, Keycloak dump when its image
  changed, Caddy restart) and cleanup.
- `LOCAL_LOGIN_ENABLED` (default `true`) for SSO-only operation. Set to
  `false`, the API refuses `POST /api/auth/login` with `403`, ends open
  password sessions on their next request, and `GET /api/auth/config` reports
  `local_login_enabled: false`, so the login page shows only the SSO button.
  The setting is ignored while `OIDC_ENABLED=false`, so nobody is locked out.
  The bootstrap admin and `create-admin` still create local accounts; they can
  sign in once local login is switched on again (see docs/OPERATIONS.md).
- Stuck jobs are detected: a job that is `running` while no worker holds its
  run lease (worker hard-killed, job killed at the hard time limit) shows up
  in the Prometheus gauge `whisperx_jobs_stuck` and in
  `python -m app.manage stuck-jobs` (exit code 1 if there are any) at most
  two minutes after its worker died. `stuck-jobs --fail` marks them failed so
  their owners can start them again. Otherwise such a job shows "running"
  until the broker redelivers it or the maintenance service fails it (hard
  time limit plus 1 h).
- Container healthchecks for `caddy`, `minio`, `worker` and `worker-gpu`
  (`docker compose ps` shows their status). Caddy answers on a new plain-HTTP
  site `:8099` bound to the container's loopback (not published, the admin API
  stays off): a custom `CADDYFILE` needs that block too. MinIO uses
  `/minio/health/live`. The workers touch `/tmp/worker-heartbeat` every 15 s
  while connected to the broker; the check fails once it is older than 90 s
  (stuck worker, lost Redis connection) and recovers after a reconnect. The
  checks only report: Docker does not restart unhealthy containers, and
  `minio-init` still waits with its own loop.
- **Static analysis in CI** (new blocking job `sast`): Bandit 1.9.4 over
  `backend/app`, `backend/alembic`, `backend/tests` and `scripts/` (every
  check at every severity and confidence), Semgrep 1.187.0 with the registry
  rulesets for Python, FastAPI, React, TypeScript/JavaScript, Dockerfiles,
  Compose, secrets, OWASP Top 10, security-audit and GitHub Actions over the
  whole repository, tests included (`--metrics=off`), and zizmor 1.33.1 over
  the workflows (offline, auditor persona). Any finding that is not suppressed
  fails the job; the tools come hash-locked from `ci/requirements-sast.txt`.
  The scan before going public found nothing exploitable; its fixes are listed
  under Security, Changed and Fixed. Every other finding is a reviewed false
  positive or a documented accepted risk and is suppressed at its line with
  the rule ID and the reason; the only exclusions by configuration are asserts
  in the tests and zizmor's audit of unnamed jobs. docs/SECURITY.md
  ("Static analysis (SAST)") describes the levels and when a suppression is
  allowed, CONTRIBUTING.md how to run the checks locally. Semgrep's registry
  rulesets are not version-pinned, so a newly published rule can fail a run,
  and they are downloaded on every run, so an outage of semgrep.dev fails the
  job too (re-run it); their licence does not allow copying them into the
  repository. Semgrep takes a file for a Dockerfile only if its name ends in
  `Dockerfile` or `dockerfile`, so a second scan runs the Dockerfile rules on
  `backend/Dockerfile.gpu` by name, and a test requires every other Dockerfile
  it does not recognise in that scan. `--error` does not fail on code Semgrep
  could parse only in part, so `scripts/check-semgrep-errors.py` does, except
  for the one known gap: bash's `10#` base prefix in
  `backup/restore-probe.sh`, checked region by region, so any other region
  Semgrep skips in that file fails too; `--max-target-bytes=0` keeps Semgrep
  from skipping large files without an error. `backend/Dockerfile` spells the
  empty default of `NLTK_ALLOW_PROXIED_URLOPEN` as `""` (the same for Docker),
  because Semgrep skipped the NLTK download step after a bare `=`. A `# nosec`
  covers the whole dict or call around the value, and one whose test IDs
  Bandit does not know switches off every test, so
  `scripts/check-bandit-suppressions.py` matches the suppressions against a
  second Bandit run without them: every finding needs a `# nosec` naming it on
  its own line, every `# nosec` names exactly the findings of its line, and a
  file Bandit could not scan fails the job. Unit tests keep every Semgrep
  suppression in the exact form `# nosemgrep: <rule-id>` (Semgrep reads other
  spellings as covering every rule) and every call and function to one literal
  password at most (B106 and B107 report only the first). The job waits for
  the `locks` job like the other jobs that install from a lock. CodeQL follows
  once the repository is public.

### Changed

- **Documentation in English first**: `docs/*.md` are now the English
  guides, translated from the German originals, with German versions in
  `docs/de/` and French versions in `docs/fr/`; every page starts with a
  language switcher, and the README exists in German and French
  (`docs/de/README.md`, `docs/fr/README.md`). The privacy guide, formerly
  `DATENSCHUTZ.md`, is now `docs/PRIVACY.md` (German: `docs/de/PRIVACY.md`). Comments in the
  configuration templates and tests refer to the English section names.
- The Prometheus alert summaries and descriptions
  (`observability/alerts.yml`) and the last German comments in
  `.env.example` are in English now. Alertmanager routes or templates that
  match on the old German texts need the new ones.
- The web interface looks slightly different after the accessibility work
  (see Fixed). In the dark theme the main buttons carry near-black instead of
  white text. Status badges and alerts use darker shades of their colour, and
  light-theme hints a slightly darker grey. Form fields have a visible border,
  and an invalid field a doubled red one. The chosen theme option and the
  current page in the navigation are outlined or underlined, and keyboard
  focus shows an accent ring. The file names in "My transcriptions" are links.
  The browser tab shows the page name before the brand. **Operators with their
  own accent colours:** `BRAND_PRIMARY` needs at least 4.5:1 contrast against
  white and `BRAND_PRIMARY_DARK` at least 4.5:1 against `#0d0f13`, the dark
  theme's new button text (README, "Branding"); the defaults reach 5.17:1 and
  5.21:1.
- `DELETE /api/admin/users/{id}` answers `202` with
  `{"status": "pending", "reason": …}` while the erasure waits for a running
  job (`active_jobs`) or could not reach object storage or Redis (`storage`;
  nothing is deleted then, the account stays locked); `204` still means the
  account is gone. Repeating the call retries a pending erasure.
- Deleting a job removes its objects before its database row and no longer
  ignores storage errors: if MinIO is unreachable the API answers `503` and the
  job stays, instead of leaving its files behind without a job. The source
  file stays while another job of the same user references the same upload.
  Transcripts a worker uploads after its job was deleted are removed again.
- The worker sends no completion e-mail to accounts that are disabled or being
  deleted.
- **The app owns the bucket lifecycle (ILM) rules; `minio-init` no longer adds
  the 3-day (uploads) and 30-day (transcripts) rules.** In mode `on` the
  maintenance service keeps one prefix-scoped rule per area,
  `skriptor-retention-uploads` and `skriptor-retention-transcripts` (also
  when both areas share one bucket), as a backstop behind its own deletion:
  transcripts expire 7 days after `transcript_days`, uploads 7 days after
  `media_max_days` but never before an unfinished job can have ended (11 days
  with the default settings), so the rule does not delete the media of a job
  that is still waiting or running. A period of `0` means no rule. In
  `dry_run`, in `off` and while the upgrade preview is pending, the buckets
  have no lifecycle rule at all, so nothing expires before an admin activates
  retention. Settings changes reach the buckets at the next poll (every 30
  seconds; after a run in progress has ended). **The app replaces the whole
  lifecycle configuration of both buckets: rules added by hand are removed.**
- **Downloads of results that no longer exist answer `410 Gone`** (T52):
  after retention deleted a job's results (before, `404` "Artefakt nicht
  gefunden"), and when the object is missing in storage, e.g. expired by a
  lifecycle rule (before, presigned mode handed out a URL that failed in the
  browser and proxy mode answered `500`); storage errors while checking answer
  `503`. The job page shows "Die Datei ist nicht mehr vorhanden." instead of
  an error document from storage as the transcript preview.
- Presigned download URLs ask the browser not to cache the transcript
  (`response-cache-control: no-store`), so a deleted transcript does not stay
  in the browser's disk cache.
- Canceling a job that had not started yet sets its end time
  (`finished_at`); retention periods and the shown deletion date count from
  it.
- **Bundled Keycloak runs in production mode** (`kc.sh start --optimized`
  instead of `start-dev`). Compose builds a local image from the new
  `keycloak/Dockerfile`, which now holds the Keycloak pin (26.8.2, below) and
  bakes in the database vendor, the health endpoint and `KC_RELATIVE_PATH`.
  Public URLs come only from `KC_HOSTNAME_URL` (`KC_HOSTNAME_STRICT=true`), and
  `KC_CACHE=local` keeps the single node out of clustering. Realm, users and
  sessions stay; there is no data migration. Switch with
  `docker compose up -d --build keycloak`, and do the same after changing
  `KC_RELATIVE_PATH` or the Keycloak version: otherwise Keycloak refuses to
  start ("build time options have values that differ"). `docker compose pull`
  now skips the `keycloak` service. `scripts/test-keycloak-prod.sh` (CI)
  builds and starts it for multihost and subpath.
- Base images: Python 3.13.18, Node.js 22.23.5, Alpine 3.24.4.
- **Bundled Keycloak 26.8.0 → 26.8.2** (image tag `26.8.2-3`, a rebuild of
  26.8.2 on an updated base image). The database schema does not change (the
  Liquibase changelog is the one of 26.8.0), but the first start migrates the
  realm data ("Migrating older model to 26.8.2"), which 26.8.0 cannot take
  back: every realm gets the new client scope `kc-admin-api`, a default scope
  of `admin-cli` and `security-admin-console`, and the client registration
  policies *Default Roles Disabled* (anonymous and authenticated) and *Full
  Scope Disabled* (authenticated). The Admin REST API now accepts only tokens
  with that scope: `kcadm.sh` through `admin-cli`, as docs/OPERATIONS.md uses
  it, keeps working; your own clients or service accounts that call the Admin
  API need the `kc-admin-api` scope. Changes that matter only for realms
  configured for them: SMTP with *Enable StartTLS* fails instead of falling
  back to plaintext (26.8.1), identity-provider auto-linking needs a verified
  e-mail or *Trust Email*, SAML 1.1 parsing is off, and protocol mappers on
  clients can only be managed with `manage-realm`. The bundled realm uses none
  of these. Back up the Keycloak database, then `docker compose up -d --build
  keycloak` (single node: the rolling upgrade Keycloak does not support here
  never happens); the way back is the restore in docs/OPERATIONS.md.
- Images: Caddy 2.11.7 → 2.11.9, PostgreSQL 17.11 → 17.12 (`postgres`,
  `keycloak-db` and the `pg-backup` image), Redis 7.4.11 → 7.4.12 and
  Prometheus 3.13.4 → 3.13.5 (LTS line), all in place without dump/restore.
  Caddy 2.11.8 answers `413` as soon as a request's `Content-Length` exceeds
  its `request_body` limit (before, only once that much body had been read)
  and `400` for an invalid `Host`. PostgreSQL 17.12 asks to `REINDEX` btree
  indexes on `char(n)` columns, `gist_trgm_ops` indexes and GIN indexes
  suspected of corruption; neither the Skriptor nor the Keycloak schema has
  such indexes, so nothing needs reindexing.
- After signing in, the app returns to the page that asked for it (for SSO
  through `return_to`), e.g. the admins' mail link `/admin?approval=pending`.
- Responsive layout: below 1180px the navigation collapses behind a menu
  button (links, language, theme, account and sign-out in one panel; closes on
  navigation and Escape), long e-mail addresses are shortened in the full
  navigation, and on phones (below 640px) the job list and the user
  management show one card per row and form fields stack. The desktop layout
  is unchanged.
- **Source media is deleted as soon as its job ends** (decision D7): with
  retention active (mode `on`) and "delete on completion" set, the worker
  removes the upload when the job succeeds, fails or is canceled (also when a
  job ends before it ran, and when an ended job is delivered again); the
  retention run's media step retries what failed. In preview or `off`
  nothing changes. A job sharing its upload with an unfinished job keeps it.
- One upload, one job: `POST /api/jobs` with an object key that a job already
  uses answers `409` (an idempotent replay with the same `Idempotency-Key`
  still answers with its job). Deleting the media of one job could otherwise
  pull it from under another. In proxy mode an upload URL accepts one `PUT`
  only (`403` afterwards), so the recording cannot be put back after it was
  deleted.
- Completion e-mails contain status and link only; the recording's filename
  only with `NOTIFY_INCLUDE_FILENAME=true` (default `false`). They go only to
  verified addresses (no `…@sso.local` placeholders) of accounts that have
  not switched them off.
- SSO accounts no longer store the display name from the identity provider
  (decision D16; the UI never showed it); one stored before is removed at the
  next sign-in and by migration `0006`. `OIDC_SCOPES` keeps its default
  `openid profile email`; `profile` is optional now.
- Migration `0006` (data only) clears the display names of SSO accounts and
  replaces e-mail addresses in audit rows by their reference. It needs the
  deployment's `app_secret_key` (the `migrate` service has it); references
  depend on it.
- The `maintenance` service mounts the volume `erasurejournal` at
  `/var/lib/skriptor/journal` (`ERASURE_JOURNAL_DIR`); the API image creates
  that directory for the app user. `users.deletion_requested_by` accepts
  `restore`.
- Migration `0007` only adds: the table `erasure_journal`, seeded with the
  deletions the audit log still records (`user_deleted`, `job_deleted` whose
  account or job no longer exists), and `restore` as a deletion origin.
  `alembic downgrade 0006` drops the table again (the journal file stays) and
  turns `restore` into `admin`. When the journal file is gone (volume
  recreated), the maintenance service writes every entry of the table into it
  again.
- API, worker and maintenance logs use one format: lines from libraries
  (uvicorn's server and error lines, SQLAlchemy, Celery, the ML stack) pass
  through the same structlog processors as the app's own events, so with
  `ENVIRONMENT=prod`
  they are JSON lines with `timestamp`, `level` and `logger` instead of bare
  messages. The worker no longer uses Celery's log format or turns the app's
  log lines into `WARNING` records; `LOG_LEVEL` applies to it, and the
  `--loglevel` of the worker command has no effect any more. httpx logs only
  warnings (at INFO it logged every outgoing URL, the HIBP range prefix of a
  password hash included). uvicorn's access log stays off; the API's own
  `http_request` line replaces it (see "Security").
- **HSTS covers this host only by default:** Caddy sends
  `Strict-Transport-Security: max-age=31536000` in both deployment modes;
  `includeSubDomains` and `preload` are opt-in via `HSTS_VALUE` (the complete
  header value). Before, the multihost Caddyfile sent
  `max-age=31536000; includeSubDomains; preload`, and `preload` counts as
  consent to put the domain on the browsers' preload list (hstspreload.org),
  which forces HTTPS on every subdomain and takes months to undo; the subpath
  Caddyfile sent `includeSubDomains` for a host it shares with other apps.
  Browsers adopt the new value on their next visit. To keep the old header, set
  `HSTS_VALUE="max-age=31536000; includeSubDomains; preload"` (multihost; a
  domain on the preload list needs it) or
  `HSTS_VALUE="max-age=31536000; includeSubDomains"` (subpath) and run
  `docker compose up -d caddy`.
- Deploys no longer kill running jobs after 10 seconds. `docker compose up -d`,
  `stop`, `restart` and `down` now give the workers up to
  `WORKER_STOP_GRACE_PERIOD` (default `30m`) to finish the running job (Celery's
  warm shutdown; an idle worker stops at once), and the api 75 s. uvicorn lets
  in-flight requests such as proxy uploads run for up to 60 s
  (`UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN` in the api image), then cancels them, and
  the api now waits for their cleanup before it exits, so a partial upload file
  is deleted at once instead of staying on the `apicache` volume until a later
  start removes it.
  **Drain the worker before every update:** `docker compose up -d` starts the
  containers it recreates only after all old ones have stopped. An update
  (`make up`) while a job runs recreates api and worker, so the api, and any
  other recreated service such as Caddy, stays down until that job has
  finished, for up to `WORKER_STOP_GRACE_PERIOD` (30 minutes by default; before
  this change about 10 seconds). docs/OPERATIONS.md ("Drain") lists the steps:
  stop the worker taking new jobs, wait while the api keeps serving, then
  update. Drain also before a host reboot (Docker stops all containers at once,
  databases included) and before the first update to this version (containers
  keep the timeout they were created with). `docker compose down` can likewise
  take that long while a job runs; `-t 5` stops at once.
- `/api/readyz` also checks MinIO: one signed `HEAD` per bucket (reachable,
  credentials valid, both buckets present), with 2 s timeouts, no retries and
  at most two probe threads. Monitoring that polls it now gets `503` when
  MinIO is down or a bucket is missing (`"minio": "error: BucketMissing"`).
- **Backup profile upgrade:** `pg-backup` now runs the locally built image
  `skriptor/backup` (`backup/Dockerfile`: the pinned PostgreSQL image plus
  age and the MinIO client from Alpine) and refuses to start without
  `BACKUP_AGE_RECIPIENTS`: until it is set, the service restarts in a loop
  and writes no backups at all. Create a key pair with `age-keygen` on an
  admin machine, put the public key into `.env`, then build and start only
  this service: `docker compose build pg-backup` and
  `docker compose up -d pg-backup` (docs/OPERATIONS.md, "Backups").
  Remove compose overrides that set `image`, `entrypoint` or `command` of
  `pg-backup`; they would replace the new image or its command.
  Unencrypted `whisperx-<ts>.dump` files of older versions are no longer
  rotated (the service warns about them): delete them once the first
  encrypted set exists. A failed `pg_dump` no longer leaves a partial dump
  that counted towards the dumps kept, which let a series of failed runs
  rotate out every good dump. It keeps the `BACKUP_KEEP` newest files of each
  kind (formerly 14 dumps) plus every file of the `BACKUP_KEEP` newest
  complete sets, and stops with an error instead of deleting backups when the
  value is not a whole number of at least 1 or has a leading zero (`00` would
  have deleted every backup). It mounts the `erasurejournal` volume read-only
  to copy the journal into `./backups/erasure-journal.jsonl` (mode 0644, so
  `make erasure-replay FILE=…` reads it without root). The backup service uses
  the bucket-scoped MinIO service user to read the transcripts bucket, never
  the root credentials.
- The production bundle stays equivalent after the Vite 7 update:
  `vite.config.ts` pins Vite 5's browser target (Chrome 87, Edge 88,
  Firefox 78, Safari 14; Vite 7 would raise it to Chrome/Edge 107, Firefox
  104, Safari 16) and keeps the license headers of React and React Router in
  the bundle (Vite 6+ strips them). Same files and texts; CommonJS
  dependencies (React) are now wrapped lazily, +1.4 kB (+0.7 kB gzip).
  Running the frontend toolchain on the host needs Node.js 22.22.2 or newer
  (the build alone 22.12; the tests need jsdom 31's floor).
- **Backend dependencies:** every pin in `backend/pyproject.toml` (base and
  `[dev]`) is current and `backend/requirements.lock` is re-locked with all
  transitive packages: fastapi 0.133.1 → 0.165.1, starlette 1.3.1 → 1.10.0,
  uvicorn 0.34.0 → 0.55.0, pydantic 2.10.4 → 2.14.4, pydantic-settings
  2.7.1 → 2.16.4, SQLAlchemy 2.0.36 → 2.1.9, psycopg 3.2.3 → 3.3.9, Alembic
  1.14.0 → 1.20.1, email-validator 2.2.0 → 2.4.0, pwdlib 0.2.1 → 0.4.2,
  pyotp 2.9.0 → 2.12.4, python-multipart 0.0.32 → 0.0.34, httpx 0.28.1 →
  0.29.0, structlog 24.4.0 → 26.1.0, minio 7.2.12 → 7.2.20,
  prometheus-client 0.21.1 → 0.26.0; for development ruff 0.8.4 → 0.17.6,
  pytest-asyncio 0.25.0 → 1.5.0 and testcontainers 4.13.3 → 4.15.0. No
  migration and no configuration change.
  - Celery 5.4.0 → 5.7.0, kombu 5.6.2 → 5.7.0 and redis-py 5.2.1 → 8.2.0
    move together (kombu 5.7 refuses redis-py before 6.1). kombu is declared
    with its `[redis]` extra: its Redis transport imports `packaging`, which
    only that extra installs, and the worker would not start without it.
    `tzdata` is a direct dependency: Celery 5.7 no longer pulls it in on
    Linux, and `zoneinfo` needs it where an image has no system time zone
    database (the NGC base of the GPU worker is not guaranteed to have one).
  - redis-py 8 talks RESP3 to Redis by default (the replies keep their
    previous shape) and gives the app's Redis clients a 5-second connect and
    read timeout instead of none, so a hanging Redis fails a request instead
    of blocking it; no command the app sends waits that long. The Celery
    broker and result backend connections keep their own timeouts.
  - fastapi 0.137 and later keep an included router's routes as declared:
    the matched route no longer carries the `include_router` prefix. The
    request log line and the `route` label of
    `whisperx_http_request_duration_seconds` still show the full template
    (`/api/jobs/{job_id}`); dashboards and alert rules need no change.
    fastapi now pulls in `opentelemetry-api` (no SDK, no exporter: nothing is
    sent).
  - fastapi deprecates its `root_path` argument, and every API start of a
    subpath install (`BASE_PATH` set) printed a `FastAPIDeprecationWarning`
    outside the structured log. A small ASGI middleware (`app/root_path.py`)
    now sets the prefix the way fastapi did itself; URLs, the OpenAPI
    `servers` entry and the docs page stay the same, and a fastapi release
    that drops the argument cannot break subpath installs.
- **Worker ML stack** (`[worker]` in `backend/pyproject.toml` and
  `backend/requirements-gpu.lock`): transformers 4.57.6 → 5.24.1, nltk
  3.10.0 → 3.10.4 and whisperx 3.8.6 → 3.8.7rc1. The whisperx release
  candidate ships the same code as 3.8.6; it only drops 3.8.6's
  `huggingface-hub<1.0` cap, which ruled out transformers 5 (it needs
  huggingface-hub 1.31 or newer). With it come huggingface-hub 2.5 (HTTP via
  httpx2 instead of requests) and tokenizers 0.23; the GPU lock also gains
  regex, safetensors and idna, whose NGC 25.10 versions are older than
  transformers 5 and huggingface-hub need, and the new dependencies typer,
  shellingham, truststore, httpx2 and httpcore2. pyannote.audio, faster-whisper
  and the rest of the stack keep their versions; no configuration change.
  - Checked without a GPU: the CPU worker's dependencies resolve for amd64 and
    arm64; an offline smoke test on CPU runs WhisperX's batched ASR pipeline
    (a `transformers.Pipeline` subclass) through transformers 5, the bundled
    pyannote VAD model, alignment on the Hugging Face path and the subtitle
    writers, with the versions of the GPU lock; nltk 3.10.4 downloads
    punkt/punkt_tab at build time and the worker user (uid 10001) loads them.
    nltk now refuses data that is not owned by root or the current user or
    that is group- or world-writable; the images keep the data root-owned
    with mode 755/644. It also refuses to download through an HTTP(S) proxy
    unless `NLTK_ALLOW_PROXIED_URLOPEN=1` is set: a build host that reaches
    the internet only through a proxy fails at the punkt download. For the
    CPU worker, `NLTK_ALLOW_PROXIED_URLOPEN=1` in `.env` lets the build use a
    proxy you trust; the GPU image has no such switch yet. The CPU image's
    download step may no longer fail silently: an image without the data
    aligned no job (whisperx's own download at runtime fails the same way, and
    the worker only logged `align_skipped`), so the build now stops, like the
    GPU build always did.
  - **GPU worker: not yet verified on the DGX Spark.** The lock is checked
    against the package list of the NGC 25.10 image, and every package
    downloads for linux/aarch64 cp312 with its hash (antlr4-python3-runtime
    as an sdist, which the build compiles, as before). A simulated `pip check`
    over the NGC packages, the base install and the lock finds one new
    metadata conflict: kombu 5.7's `[redis]` extra pins `packaging==26.3`, so
    the base install upgrades NGC's packaging 25.0, while NVIDIA DALI
    (`nvidia-dali-cuda130` 1.51.2, not used by the worker) declares
    `packaging<=25.0`. The other entries are known and harmless; docs/GPU.md
    now lists every expected line (whisperx's torch, torchaudio and
    torchvision pins, torchaudio's `torch==2.9.1`, numba's `numpy<2.4` and
    NGC's own nvidia-resiliency-ext without pynvml).
    Build the image on the target and run a job with alignment and
    diarization before relying on it (docs/GPU.md); to go back, rebuild the
    GPU worker from the previous version.
- **CPU worker torch stack:** torch 2.8.0 → 2.15.0 and torchaudio 2.8.0 →
  2.11.1 from the PyTorch CPU index, with torchcodec pinned at 0.17.0
  (`TORCH_SPEC` in `backend/Dockerfile` and in the `worker` build args of
  `docker-compose.yml`; a test keeps both equal). whisperx 3.8.7rc1 still
  pins `torch~=2.8.0`, so the CPU worker now installs it like the GPU worker,
  with `--no-deps`, and the rest of the `[worker]` extra against the installed
  torch stack, which the build passes as constraints so nothing can swap it.
  A `pip check` in the build fails when `[worker]` no longer covers a runtime
  dependency of whisperx; it accepts only whisperx's replaced torch pins.
  torchaudio 2.11.1 and torchcodec 0.17 load with every torch from 2.11 on.
  Only these three wheels come from the PyTorch index; torch's own
  dependencies (sympy, networkx, setuptools …) come from PyPI like the rest.
  torchvision and (on amd64) triton, which only whisperx's metadata asked
  for, are no longer installed. No configuration change; the model cache
  stays valid. `pip install ".[worker]"` on a developer machine still
  resolves whisperx's own pins (torch 2.8); CONTRIBUTING.md shows how to
  install the image's stack instead.
  - Checked on arm64 (Docker Desktop on Apple Silicon): the build's new
    `pip check` and import steps pass, and a one-off container of the image
    transcribes a 6-second English recording made with macOS `say` through
    the worker's own pipeline (`app/transcription/pipeline.py`: Whisper
    `tiny`, int8, pyannote VAD, word alignment with torchaudio's wav2vec2
    model); every word is recognised and all 17 are aligned. Diarization was
    not run (it needs a Hugging Face token). For amd64 only the dependency
    resolution was checked; CI builds that image. Trivy 0.76.2 with CI's
    settings finds no fixable HIGH or CRITICAL vulnerability in the Debian
    packages or the ML stack; its only findings were the copies of msgpack,
    setuptools and urllib3 that pip vendors, and the worker image now drops
    pip at the end of its build, like the api image (nothing installs
    packages at runtime).
- **Frontend dependencies:** @testing-library/react 16.3.2 → 16.3.3 and
  @types/react 18.3.31 → 18.3.32; `frontend/package-lock.json` takes the
  current patch and minor releases of the build and test tree (Rollup 4.68.8,
  Babel 7.29.x, PostCSS 8.5.33, @testing-library/dom 10.4.2, Browserslist
  4.29.6), each released at least 7 days earlier, like Dependabot's cooldown.
  The production bundle is byte-identical.
  - Test environment: jsdom 25.0.1 → 31.0.1 and @testing-library/jest-dom
    6.9.1 → 8.0.0 (the line made for Vitest 5). Both run only in `npm test`;
    the tests pass unchanged. jsdom 31 drops 39 packages from the dev tree
    (among them ws, form-data and the deprecated whatwg-encoding) and needs
    Node.js 22.22.2 or newer (CONTRIBUTING.md).
- The account erasure sets its lock timeout with
  `set_config('lock_timeout', :timeout, true)` and a bound value instead of
  formatting `SET LOCAL lock_timeout = '…'` from a constant: `backend/app`
  no longer builds SQL text with an f-string. The effect is the same: the
  timeout applies to the current transaction only, and a new test checks
  that it does not stay on the pooled connection afterwards.
- The Have-I-Been-Pwned check (`HIBP_CHECK_ENABLED`) marks its SHA-1 digest
  as `usedforsecurity=False`: the range API is keyed by SHA-1, which is a
  lookup key there, not a password hash (passwords are stored with Argon2id).
  The digest is unchanged, and the check also works on Python builds with a
  FIPS-restricted OpenSSL. New unit tests pin the protocol: only the
  5-character prefix is sent (with `Add-Padding`), the suffix is matched
  locally, and API errors fail open.
- Ruff's `S105` (hardcoded password) now checks `backend/app/config.py` too,
  which was exempt as a whole, so a secret added there fails the lint. Its
  four known literals carry their suppression at the line, with the reason:
  the development defaults of `app_secret_key`, `postgres_password` and
  `minio_secret_key`, which the production check refuses, and the published
  dev OIDC client secret, which it rejects.

### Fixed

- `DEFAULT_LOCALE` takes effect: the web interface ignored it and fell back
  to German. A visitor now sees the language they picked, else their
  browser's language if the interface offers it, else `DEFAULT_LOCALE`
  (`de`, `en` or `fr`), else German; the default is not saved in the
  browser. The API reads `DEFAULT_LOCALE` without regard to case and region
  (`EN`, `en-US` and `en_GB` mean `en`). A language the interface does not
  offer also means German; the API then logs `default_locale_unsupported` at
  startup and starts as usual.
- Dates and times are written in the interface language, with the
  visitor's region where the browser names one (e.g. en-GB, fr-CH), instead
  of the browser's default locale: an English interface on a German system
  showed German dates, a French interface in an English browser US ones.
- File sizes (the chosen upload, the transcripts in the retention preview)
  are written in the interface language too: "1,5 MB" in German, "1,5 Mo"
  in French, instead of "1.5 MB" in every language. Sizes below 1 kB are
  written out ("512 bytes", "512 octets"); the steps stay at 1024.
- Counts of one read in the singular: the retention preview said "1
  entries" ("1 Einträge"), and the backup notes "the last 1 backups" and
  "1 days" for `BACKUP_KEEP=1` or a period of one day. Texts with a count
  now have a form per count in each language, chosen by the language's own
  rules.
- Accessibility of the web interface (WCAG 2.2 AA, the level EN 301 549 and
  BITV 2.0 ask of public bodies), after an audit of every page:
  - Keyboard users can choose a file for upload (the drop zone is a button
    that Enter and Space open) and open an earlier transcription from the job
    list (the file name is a link); both worked only with a mouse.
  - Every form field has a name for screen readers: the change-password
    page, the upload form (quality, language, speakers, output formats as a
    group), the job list's status filter, and the 2FA fields on the account
    page, which also get `autocomplete` (`current-password`,
    `one-time-code`). The SSO sign-in is one button instead of a button
    inside a link.
  - Errors, results and progress are announced: alerts are `role="alert"`,
    results such as "Saved." sit in status regions that stay in the page,
    the upload progress is a progress bar with a status message in 25 %
    steps, a job's status badge is a status, and spinners say "Loading …".
  - Focus stays where users expect it: on the 2FA code field when sign-in
    asks for it, in the 2FA and account-deletion cards after each step, on
    the page heading after actions that remove the focused button (user
    management, cancelling a job), back on the menu button when Escape closes
    the phone menu, and clear of the sticky header (`scroll-padding`).
    Keyboard focus is visible on every control, the transcript can be
    scrolled with the keys.
  - The page language follows the chosen interface language from the start,
    each page has its own title, the language select has a translated name,
    and the server's German messages and the retention run's English summary
    are marked with their language, so screen readers use the right voice.
  - Text, badges, alerts, field borders and focus indicators reach 4.5:1
    (text) and 3:1 (controls) in both themes, and states no longer rely on
    colour alone; `src/styles.test.ts` checks the ratios. The language and
    theme controls wrap instead of overflowing on 320 px wide screens.
  - The pages that showed a bare "Fehler 500" or "[object Object]" (change
    password) now show the server's detail or a translated message.
- The SPA no longer rewrites the tab icon link on every branding update when
  it already shows the logo: it compared the link's resolved absolute URL
  with the path it builds, which never matched.
- Long transcriptions are no longer handed out a second time while they still
  run. The Redis broker put every unacknowledged job back into the queue after
  one hour (kombu's default `visibility_timeout`), while the hard time limit
  allows 6 h 40 min with the default `MAX_AUDIO_SECONDS`; with more than one
  worker the job then ran twice. The visibility timeout now follows the hard
  limit (hard limit + 1 h, about 7 h 40 min by default), and a run lease in
  Redis (`lease:<job_id>`, renewed every 30 s) lets only one worker run a job:
  a redelivered copy, e.g. after a broker reconnect, waits for the lease and
  gives up while a live worker holds it, but takes over within two minutes
  when that worker has died. After a worker crash the job therefore restarts
  up to two minutes later than before; after a hard kill of the whole worker
  the broker redelivers it only after the visibility timeout, unless the
  maintenance service has failed it by then (`stuck-jobs --fail` does that at
  once). `worker_cancel_long_running_tasks_on_connection_loss` is
  pinned to `false`, so a broker reconnect keeps running jobs alive also once
  Celery 6 changes that default.
- `WHISPERX_BATCH_SIZE` from `.env` now applies to jobs from the web UI. The
  API used to store its built-in default (8) in every job that did not request
  a `batch_size` (the web UI never does), because the API container does not
  receive the variable, and the worker used that stored value. The API now
  stores `batch_size: null` and the worker applies its own setting (CPU
  default 4, GPU default 16); the `asr_done` log line shows the value used.
  An explicit `batch_size` and the `USER_MAX_BATCH_SIZE` cap work as before.
  Jobs created before the update keep their stored 8. On a GPU host the value
  used rises from 8 to the configured one (default 16), so the ASR step needs
  more GPU memory; to keep the previous behaviour set `WHISPERX_BATCH_SIZE=8`
  and recreate only the worker (drain it first, docs/OPERATIONS.md):
  `docker compose up -d --no-build worker-gpu`.
- CI: the gitleaks job no longer fails on the fake MinIO root secret of the
  fake-mc tests (`backend/tests/test_minio_service_user.py`); its
  fingerprints are listed in the new `.gitleaksignore` (one per commit that
  changed the line), since gitleaks scans the whole history.
- The runtime settings loader (`app/runtime_settings.py`) raises a
  `RuntimeError` when the settings row is still missing after it seeded it,
  instead of checking that with `assert`: `python -O` strips asserts, and the
  callers would then have failed later, far from the cause. Ruff's `S101`
  (assert) now applies to `backend/app` too; only `tests/` may use asserts.
- The worker logs the two best-effort cleanups at the end of a job when they
  fail, instead of passing over them silently: `cuda_empty_cache_failed` when
  releasing the GPU cache fails (often the first sign of a broken CUDA context
  that fails the following jobs too) and `job_keys_cleanup_failed` when Redis
  cannot delete the job's cancel and delivery keys (they expire after a day
  anyway). The job's result is unchanged. Ruff's `S110` (silent
  `try`/`except`/`pass`) now applies to `backend/app` too.
- CI: the image-pin check of the `compose` job gets the Dockerfile list
  NUL-separated (`git ls-files -z … | xargs -0`) instead of from an unquoted
  `$(git ls-files …)`, which split file names at whitespace and expanded globs
  in them (shellcheck SC2046; harmless with today's file names). A unit test
  keeps such lists out of the workflow.

### Removed

- `DEPLOY_MODE` and `TLS_MODE` from `.env.example`, `.env.subpath.example`,
  the docs and the caddy service: neither setting ever had an effect. The
  deployment mode is `CADDYFILE` (`Caddyfile` or `Caddyfile.subpath`) together
  with `BASE_PATH`/`BASE_SEG`/`VITE_BASE_PATH` and `STORAGE_PROXY_MODE`;
  `.env.example` now sets `CADDYFILE=Caddyfile` (the default) explicitly. TLS
  stays `tls internal` in the Caddyfiles (real certificates: docs/OPERATIONS.md,
  "TLS / domains"). Both lines may stay in an existing `.env`, they are
  ignored. The next `docker compose up -d` recreates the caddy container once
  (its environment changed). A unit test now fails when an `.env` template sets
  a key that docker-compose.yml does not use, or when the caddy service passes
  a variable that no Caddyfile reads.

### Documentation

- A unit test (`backend/tests/test_docs_languages.py`) keeps the three
  languages of the documentation in step: every guide and the README exist
  in English, German and French with the language switcher, the same
  headings and the same code blocks (only comments are translated), every
  relative link and anchor resolves, and every reference to a section by
  name from outside `docs/` names a heading of that language's guide. The
  runbook checks of `test_runbooks.py` run on the English and the German
  runbook.
- New README screenshots show the current look in the light and dark theme
  and the sign-in page in German and French.
- New `docs/RUNBOOKS.md`: draining the worker before it stops
  (`celery control cancel_consumer`/`add_consumer`, so a running job neither
  holds up an update nor is killed at the end of the stop grace period),
  rotating every secret (database roles including the least-privilege role,
  Redis, MinIO root credentials and service user, OIDC client, HF token and
  SMTP password, and an emergency rotation of `app_secret_key` that switches
  off 2FA for all accounts and ends all sessions), restoring the application
  database from an unencrypted dump (the encrypted sets of the `backup`
  profile: docs/OPERATIONS.md, "Backups") with the erasure-journal replay,
  restoring the bundled Keycloak's database, rebuilding after a total loss,
  and the operating limits (single node, failure matrix, RPO/RTO, throughput,
  what is deliberately not provided). The database commands read the role
  and database name from the `postgres` container, so they also work with
  the `skriptor` names of `.env.subpath.example`. Steps that change state are
  chained with `&&`: a failed `psql`, `pg_restore` or `kcadm` call, an
  unreadable dump, an empty new secret or an unset worker variable stops the
  chain before services are recreated, a database is dropped or a secret file
  is replaced. A restore ends all sessions, so privileges revoked after the
  dump do not come back in an open session. Keycloak dumps go to the new,
  gitignored `backups-keycloak/` directory. A unit test checks the services,
  secrets, volumes, make targets, CLI commands, Celery queue, Redis keys,
  database names and table columns its commands use, that each shell block
  parses, and, with stubbed `docker` and `make`, that a failing step stops
  the rest of its chain.
- docs/SECURITY.md lists more known limitations. **MinIO:** the project is
  archived; the stack now builds MinIO from Alpine's package of the last
  community release (see Security), which still has open advisories, several
  without a fix, and in multihost mode its S3 API is public (the S3 site
  refuses the requests that trigger them). Moving to a maintained S3 server
  remains open. **NGC base:** the GPU image keeps Jupyter and other tools of
  the NGC image with known advisories that the worker never imports.
  **Third-party images:** the open findings of the Caddy (among them a crash
  of its HTTP/1 server, GO-2026-6859), PostgreSQL, Redis, Keycloak and
  Prometheus images, and the upstream rebuilds that close them once they are
  past the 7-day cooldown. **CPU worker:** the Debian findings without a fix
  (ffmpeg, libxml2) and how decoding is bounded. **GitHub Actions:** the npm
  packages bundled in the pinned actions. **SAST tools:** the advisories of
  the dependencies Semgrep pins (mcp, wcmatch, OpenTelemetry), which the scan
  does not reach. Also the Go modules of
  Alpine-packaged programs (MinIO, `mcli`, age), which Trivy does not report.
  A closing table lists every known advisory that stays open, why, and what
  closes it.
- docs/SECURITY.md notes that GitHub switches the weekly CI run off in a
  public repository after 60 days without activity, without a failing run,
  and how to check and re-enable it (`gh workflow list --all`, `gh workflow
  enable ci.yml`): only that run looks at the images, the GPU lock and the
  CTranslate2 tag without a push.
- docs/SECURITY.md ("Containers") notes that, apart from Caddy, MinIO is the
  only root container that handles requests from the internet (the S3 API in
  multihost mode) and runs an unmaintained release; moving it to a fixed
  non-root user stays open, as it needs an ownership migration of the
  `miniodata` volume with a way back.

## [0.2.0] — 2026-12-02

Hardening release. It tightens client-IP trust behind proxies, the bundled
Keycloak, OIDC roles and e-mail trust, upload, decoder and worker limits, adds
per-user quotas, pins third-party and base images by digest and the backend
base dependencies with hashes, and extends CI with dependency, image and
secret scanning. There is **no application database
migration**, but several defaults changed and `ENVIRONMENT=prod` now refuses
to start with insecure settings that 0.1.0 accepted: read *Upgrading from
0.1.0* before updating an existing installation.

### Upgrading from 0.1.0

1. **Back up first:** PostgreSQL, the MinIO volume and, with the `keycloak`
   profile, the Keycloak database:

   ```bash
   docker compose exec -T keycloak-db pg_dump -U keycloak -d keycloak -F c > kc-$(date +%F).dump
   ```

   Keycloak 26.8.0 migrates its database schema **irreversibly** on the first
   start. Rolling back only the image does not work: Keycloak 26.0 starts on
   the migrated schema but every login fails with HTTP 500. The way back is
   restoring that dump (docs/OPERATIONS.md, "Image-Pinning").
2. **Images:** third-party images are now pinned as `tag@digest`
   (`minio/minio` and `minio/mc` stay pinned by digest only, unchanged since
   0.1.0), and these were updated: PostgreSQL 17.2 → 17.11 (`postgres`,
   `keycloak-db`, `pg-backup`; minor update in place, no dump/restore
   needed), Redis 7.4 → 7.4.11, Caddy
   2.8 → 2.11.7, Keycloak 26.0 → 26.8.0, Prometheus 2.55.1 → 3.13.4
   (`observability` profile; configuration unchanged, it keeps no data). The
   new Caddyfiles use options that Caddy < 2.11.6 rejects, so rolling Caddy
   back needs the 0.1.0 Caddyfiles as well. Images pulled by digest are listed
   as `<none>` by `docker images`; do not run `docker image prune` between
   `docker compose pull` and `up`. An external Redis must be ≥ 7.0 (the
   rate-limit counters use `EXPIRE … NX`).
3. **Secrets:** run `make secrets` (or `scripts/gen-secrets.sh`) before
   starting the `keycloak` profile. It only creates missing files, here the
   new `secrets/keycloak_demo_password`, and never overwrites existing ones.
   The `keycloak` service refuses to start while `secrets/oidc_client_secret`
   or `secrets/keycloak_demo_password` is missing or empty. The script warns
   if `secrets/oidc_client_secret` still holds the public dev value that
   0.1.0 wrote.
4. **Production guard:** with `ENVIRONMENT=prod`, `api`, `migrate`, the
   workers and `python -m app.manage` refuse to start if `app_secret_key` is
   shorter than 32 characters, the PostgreSQL, Redis or MinIO credentials are
   empty or placeholders, `COOKIE_SECURE=false` is set, or `OIDC_ENABLED=true`
   is combined with the public dev OIDC client secret. The error names the
   settings, never their values. Check the new image before restarting:

   ```bash
   docker compose build api
   docker compose run --rm --no-deps api python -c "import app.config; print('prod guard ok')"
   ```

   Do **not** regenerate `app_secret_key` on an existing instance: the key
   that encrypts stored TOTP secrets and the CSRF token signatures are derived
   from it, so stored 2FA secrets would become unreadable.
5. **Bundled Keycloak set up with 0.1.0:** its realm was imported with a client
   secret and demo-user passwords that are public (they are part of the 0.1.0
   sources), and `--import-realm` never updates an existing realm, so none of
   this release's realm changes reach it. Rotate the secret of the `skriptor`
   client in Keycloak and write the new value to `secrets/oidc_client_secret`,
   delete or disable the demo users `sso-admin` and `sso-user`, and enable
   brute-force protection for the `skriptor` and `master` realms once with the
   `kcadm.sh` block in docs/OPERATIONS.md ("Gebündelte Keycloak härten"). The
   brute-force settings in `keycloak/realm-skriptor.json` only take effect on
   a first import. For a new installation, generate a host-specific realm
   with `python3 scripts/patch-keycloak-realm.py --public-url <APP_PUBLIC_URL>`
   and set `KEYCLOAK_REALM_FILE` before the first start. The realm file only
   covers the `skriptor` realm: run the `kcadm.sh` block for the `master`
   realm (the admin login) on every installation, new ones included.
6. **Keycloak admin console:** Caddy answers `/admin` and the `master` realm
   with `403` unless the client IP is in `KC_ADMIN_ALLOW` (space-separated
   CIDRs, default `private_ranges`), and Keycloak paths that contain `;` with
   `400`. Add your admin or VPN network, or use `kcadm.sh` via
   `docker compose exec keycloak`. The block relies on Caddy seeing the real
   client IP: if clients appear with a private gateway address (Docker's
   userland proxy, e.g. with IPv6 or Docker Desktop, or an outer proxy not
   covered by `TRUSTED_PROXIES`), the default `private_ranges` lets everyone
   through, so set `KC_ADMIN_ALLOW` to your concrete admin networks.
7. **Subpath mode behind an outer proxy** (the contract is in
   docs/OPERATIONS.md):
   - the outer proxy must send `header_up Host <APP_HOSTNAME>` (without it the
     inner Caddy answers with an empty `200`), set `tls_server_name` for SNI,
     and overwrite the client IP with
     `header_up X-Forwarded-For {remote_host}`;
   - set `TRUSTED_PROXIES` to the outer proxy's network (default
     `private_ranges`). The inner Caddy trusts `X-Forwarded-For` only from
     there; otherwise all users share the proxy's IP for rate limiting and
     the audit log;
   - an outer Caddy ≥ 2.11.6 needs `read_body_idle 5m` and `write_idle 5m` in
     its global `servers { timeouts { … } }` block, or large uploads fail with
     `502` after a one-minute stall;
   - set `CADDY_BIND_ADDRESS=127.0.0.1` so that the inner Caddy cannot be
     reached around the outer proxy (Docker-published ports bypass host
     firewalls such as ufw; before Docker Engine 28.0, hosts in the same L2
     segment could still reach ports published on 127.0.0.1). A
     containerised outer proxy that dials the host
     port via the bridge gateway or `host.docker.internal` cannot reach
     loopback; let it use the shared Docker network
     (`https://<project>-caddy-1:443`) instead.
8. **Proxy headers at the API:** uvicorn now trusts `X-Forwarded-*` only from
   private address ranges (`FORWARDED_ALLOW_IPS`, set in the image) instead of
   `*`. Override it in the container environment if your proxy reaches the API
   from another address.
9. **SSO accounts:** only realm roles and roles of the app's own client
   (`OIDC_CLIENT_ID`) count for `OIDC_ADMIN_ROLES`; a same-named role of
   another client no longer grants admin. Changing the role of an SSO account
   in the admin UI returns `409`; manage it in the identity provider. An IdP
   e-mail address is only used when the IdP marks it verified (new accounts
   without one get the `<sub>@sso.local` placeholder), and `create-admin`
   refuses SSO accounts.
10. **New and changed defaults** (all can be set in `.env`):
    - accent colour: blue (`#2563eb`, dark theme `#5b7cfa`) instead of red,
      and the bundled default logos follow. To keep the 0.1.0 look, set
      `BRAND_PRIMARY=#e2001a` and `BRAND_PRIMARY_DARK=#ff4d57` and point
      `BRAND_LOGO_LIGHT`/`BRAND_LOGO_DARK` at your own logos;
    - password login limits per client IP count failed attempts only and are
      configurable: `LOGIN_RATE_PER_MINUTE` 5 → 10, `LOGIN_RATE_PER_HOUR`
      20 → 100. New `OIDC_LOGIN_RATE_PER_MINUTE=60` caps every SSO login
      start per IP, successful or not (`0` = off; excess starts are sent back
      to the login page with an error). Lift a lockout with
      `make unlock EMAIL=… | IP=… | ALL=1`;
    - per-user quotas (admins are exempt, `0` disables a limit):
      `MAX_ACTIVE_JOBS_PER_USER=5`, `UPLOAD_RATE_PER_HOUR=30` and
      `JOB_RATE_PER_HOUR=30` answer excess requests with `429`; a requested
      `batch_size` above `USER_MAX_BATCH_SIZE=16` is lowered to it, not
      rejected;
    - resource limits: `API_MEM_LIMIT=512M` (as before, now configurable),
      new `API_PIDS_LIMIT=256`; the CPU worker, unlimited in 0.1.0, is capped
      at `WORKER_MEM_LIMIT=8G` and `WORKER_PIDS_LIMIT=1024` (raise the memory
      limit for many resident models or long audio); the GPU worker gets
      `WORKER_PIDS_LIMIT` and an opt-in `WORKER_GPU_MEM_LIMIT` (default `0` =
      off; on unified-memory GPUs measure first, see docs/OPERATIONS.md,
      "Ressourcenlimits");
    - `TRUSTED_PROXIES`, `CADDY_BIND_ADDRESS`, `KC_ADMIN_ALLOW` and
      `KEYCLOAK_REALM_FILE`: see above.
11. **API clients:** JSON endpoints reject a body without
    `Content-Type: application/json` with `422` (strict content type of the
    new FastAPI). The SPA always sends it; check your own scripts. In storage
    proxy mode, `PUT /api/uploads/blob` only accepts object keys issued by
    `POST /api/uploads` while the upload URL is valid, and an
    `Idempotency-Key` longer than 255 characters is rejected with `422`.
12. **Rebuild and restart** with `docker compose up -d --build`. Always build:
    the `skriptor/*` images exist only locally, and without a build Compose
    first tries to pull the new `:0.2.0` tags from a registry. The GPU worker
    re-runs its Python dependency layers; the CTranslate2 build stays cached.
    The 0.1.0 images keep their `:0.1.0` tags. To roll back, restore the
    Keycloak dump from step 1 (with the `keycloak` profile), then run
    `git checkout v0.1.0 && docker compose up -d` (or start your 0.1.0 copy)
    **without** `--build`.

### Security

- **Client IP behind proxies:** in subpath mode the inner Caddy trusts
  `X-Forwarded-For` only from `TRUSTED_PROXIES` and forwards exactly one
  client IP to the API and Keycloak, so clients can no longer spoof the IP
  used for rate limiting and the audit log. uvicorn trusts proxy headers only
  from private address ranges instead of `*`. `CADDY_BIND_ADDRESS` publishes
  Caddy's ports on one host address only (e.g. loopback behind an outer
  proxy).
- **Production guard:** `ENVIRONMENT=prod` fails fast on placeholder or weak
  secrets, `COOKIE_SECURE=false` and the public dev OIDC client secret;
  settings validation errors never echo input values.
- **Bundled Keycloak:** the realm file no longer contains credentials. The
  client secret and the demo-user password are placeholders that the
  `keycloak` service fills from Docker secrets on the first import, and
  `make secrets` generates random values for both.
  `scripts/patch-keycloak-realm.py` derives a host-specific realm (redirect
  URIs, random client secret, demo users removed). The admin console and the
  `master` realm are restricted to `KC_ADMIN_ALLOW`, and `;` path parameters
  are rejected so they cannot bypass that block on Keycloak versions that
  ignore them. The shipped `skriptor` realm enables brute-force protection
  (temporary lockout); the `master` realm needs a one-time `kcadm.sh` step
  (Upgrading, step 5).
- **OIDC and SSO:** admin roles come only from realm roles and the app's own
  client; role changes of SSO accounts are refused; only IdP-verified e-mail
  addresses are trusted; `create-admin` refuses to promote SSO accounts.
- **Login throttling:** the per-IP budget counts failed attempts only, so
  users behind one NAT no longer lock each other out, and unauthenticated
  OIDC login starts are capped per IP.
- **Uploads and jobs:** only object keys issued by `POST /api/uploads` are
  accepted (strict format and ownership check), proxy-mode uploads are bound
  to issued keys, the `Idempotency-Key` length is bounded, and per-user quotas
  limit active jobs, hourly uploads and jobs, and `batch_size`. Job errors
  shown to users are fixed messages; exception details stay in the worker
  log.
- **Audio decoding:** the worker bounds what ffmpeg decodes by duration,
  output size and a timeout, independent of the container metadata.
- **Containers:** configurable cgroup memory and PID limits for the API and
  the workers; the API runtime image no longer contains pip.
- **Dependencies:** fastapi 0.115.6 → 0.133.1 with starlette 1.3.1 (now a
  pinned direct dependency), PyJWT 2.10.1 → 2.15.1 and python-multipart
  0.0.20 → 0.0.32 fix the known advisories reported for the previous
  versions, including PyJWT on the OIDC `id_token` validation path. certifi
  is locked at 2026.10.23, which drops the compromised emSign root CAs
  (GHSA-6q48-6c7w-9gw2). react-router-dom is raised to ≥ 6.30.6
  (GHSA-jjmj-jmhj-qwj2). The backend image applies Debian security updates
  at build time (`apt-get upgrade`, e.g. apt and zlib), so it does not wait
  for a rebuilt upstream image; the frontend runs on Alpine 3.24.3 (musl,
  zlib).
- **Supply chain:** the API image installs the backend base dependencies
  from a hash-locked `backend/requirements.lock` (wheels only) and runs
  `pip check`; the CPU worker builds on the same locked layer, but resolves
  torch and the `[worker]` stack at build time without hashes or
  `pip check`. The frontend image installs exactly `package-lock.json` with
  `npm ci --ignore-scripts`. Third-party and base images are pinned as
  `tag@digest` (`minio/minio` and `minio/mc`, already digest-pinned in 0.1.0,
  by digest only; the BuildKit `# syntax` frontend is not digest-pinned).
  Remaining gaps are listed in docs/SECURITY.md. CI uses a read-only token,
  actions pinned to commit SHAs and no persisted credentials, and checks
  that the CTranslate2 release tag still points to the audited commit.

### Added

- `python -m app.manage unlock --email … | --ip … | --all` and `make unlock`
  to lift login lockouts and per-IP limits.
- `make lock` to regenerate `backend/requirements.lock`.
- `scripts/patch-keycloak-realm.py` (`--keep-demo-users` keeps the demo users
  for a test instance, with the generated demo password as their SSO
  password) and `scripts/test-kc-admin-block.sh`.
- Configuration: `TRUSTED_PROXIES`, `CADDY_BIND_ADDRESS`, `KC_ADMIN_ALLOW`,
  `KEYCLOAK_REALM_FILE`, `LOGIN_RATE_PER_MINUTE`, `LOGIN_RATE_PER_HOUR`,
  `OIDC_LOGIN_RATE_PER_MINUTE`, `MAX_ACTIVE_JOBS_PER_USER`,
  `UPLOAD_RATE_PER_HOUR`, `JOB_RATE_PER_HOUR`, `USER_MAX_BATCH_SIZE`,
  `API_MEM_LIMIT`, `API_PIDS_LIMIT`, `WORKER_MEM_LIMIT`, `WORKER_PIDS_LIMIT`,
  `WORKER_GPU_MEM_LIMIT`; Docker secret `keycloak_demo_password`.
- Admin UI shows "Role via Keycloak" instead of a role toggle for SSO
  accounts; the login page explains a rate-limited SSO sign-in.
- CI: `pip-audit` and `npm audit`, Trivy scans of the API, CPU worker and
  frontend images, gitleaks over the full history, lock and Caddyfile checks
  (pinned and latest Caddy), a weekly scheduled run and manual dispatch;
  Dependabot for pip, npm, Docker, Compose and GitHub Actions (minor and
  patch updates grouped; majors by hand).
- Tests for proxy-header trust, rate limiting and unlock, quotas, the
  production guard, the Keycloak realm and Caddy rules, OIDC role filtering,
  SSO provisioning, audio validation and bounded decoding, worker error
  texts, the dependency lock, image pins and release version consistency.
- Project files: `SECURITY.md` (private vulnerability reporting),
  `CODE_OF_CONDUCT.md`, issue and pull request templates, `CODEOWNERS`,
  `.editorconfig`.

### Changed

- Default accent colour is blue instead of red (`BRAND_PRIMARY`,
  `BRAND_PRIMARY_DARK`); the default logos follow.
- Login rate limits are configurable; defaults are 10 per minute and 100 per
  hour per client IP, counting failed attempts only.
- Audio whose duration `ffprobe` cannot determine (e.g. WebM recorded in a
  browser) is still accepted, as in 0.1.0, but can no longer bypass
  `MAX_AUDIO_SECONDS`: the worker bounds the decode itself and fails the job
  if the audio runs past the limit (0.1.0 decoded such files without any
  length limit).
- JSON endpoints require `Content-Type: application/json`.
- Blocking MinIO calls run in the thread pool, so large proxy uploads no
  longer stall the event loop; downloads return their database connection to
  the pool before streaming.
- Images: Caddy 2.11.7, PostgreSQL 17.11, Redis 7.4.11, Keycloak 26.8.0,
  Prometheus 3.13.4 (LTS), Python 3.13.17, Node.js 22.23.4 and Alpine 3.24.3
  (3.20 is end of life).
- Caddy: request and response bodies may idle for 5 minutes (Caddy ≥ 2.11.6
  defaults to 1 minute), subpath mode accepts request headers up to 64 KiB,
  and the `Via` header is stripped like `Server`.
- `make secrets` generates a random OIDC client secret and demo password
  instead of the fixed dev value.
- `.env.subpath.example` defaults to an external OIDC provider; the bundled
  Keycloak is the documented, hardened alternative.
- Backend tests: unit tests run without Docker; the integration tests start
  Postgres and Redis lazily with the images pinned in `docker-compose.yml`
  and are skipped without Docker (CI requires it).

### Fixed

- Rate-limit and lockout counters are created atomically together with their
  expiry; an interrupted request could leave a counter without expiry and
  thus a permanent lock.
- Keycloak healthcheck in subpath mode: health stays on `/health/*` of the
  management port, so the container no longer stays unhealthy.
- GPU worker build: removed the pip constraints file that made a from-scratch
  build fail with `resolution-too-deep` (the smoke test now asserts that the
  NGC torch survived instead); the smoke test no longer rejects a correctly
  CUDA-linked CTranslate2 (it links the CUDA runtime statically); `kombu` is
  pinned to 5.6.2 because 5.7 refuses redis-py 5.2.1 and made a rebuilt GPU
  worker crash at start.
- GPU worker build: the ML layer is now installed from a hash-locked
  `backend/requirements-gpu.lock` with `--no-deps`, at the versions verified on
  the DGX Spark. Resolved freely, newer PyPI releases (torchcodec 0.17,
  pyannote-core 6.1, …) made pip replace the NGC torch 2.9 with torch 2.15, and
  torchaudio no longer loaded, so a rebuild failed its smoke test. Regenerate
  the lock with `make lock-gpu`.

### Removed

- The fixed, public dev OIDC client secret from `make secrets`, and the
  client secret and demo passwords from `keycloak/realm-skriptor.json`.
- pip from the API runtime image.
- Unused `frontend/src/labels.ts`.

### Documentation

- docs/OPERATIONS.md: the outer-proxy contract for subpath mode gains two
  rules, an authoritative `X-Forwarded-For` (with `TRUSTED_PROXIES`) and
  raised idle timeouts for Caddy ≥ 2.11.6, and its Caddyfile example is now
  valid (multi-line blocks). New: `CADDY_BIND_ADDRESS`, the production guard,
  hardening the bundled Keycloak, and resource limits including measurements
  on unified-memory GPUs. The image-pinning section was rewritten (tag and
  digest pins, refresh, Keycloak backup and rollback).
- docs/OPERATIONS.md: the subpath example now sets `KC_HOSTNAME_URL` to the
  full public URL including the path (`https://<host>/<prefix>/auth`). The
  0.1.0 example used the origin only, which breaks Keycloak's resource and
  redirect links behind a non-stripping proxy; check your `.env` if you
  copied it.
- docs/SECURITY.md was checked statement by statement against the code and
  corrected. Secrets: the Hugging Face token belongs in `HF_TOKEN` in `.env`
  (a token in `secrets/hf_token` had no effect), and `SMTP_USER`/
  `SMTP_PASSWORD` are read from `.env` only (the 0.1.0 advice to store
  `SMTP_PASSWORD` as a Docker secret had no effect either, because Compose
  always sets the environment variable, which wins over a secret file). It
  now states explicitly that there is no PostgreSQL row-level security and
  that tenant isolation is enforced by the API's queries (a code comment had
  claimed RLS). New sections on the supply chain (hash lock, CI checks) and
  on known limitations; docs/GPU.md describes the manual CTranslate2 tag
  check.
- README notes that the detailed docs are in German and describes the CI;
  CONTRIBUTING covers the real test and CI setup and the lock refresh;
  CREDITS and NOTICE credit the NVIDIA NGC base image, and CREDITS marks
  licences outside the SPDX list as `LicenseRef-*`; operator-specific details
  were neutralised.

## [0.1.0] — 2026-07-27

Initial release of **Skriptor** (formerly "WhisperX WebUI"), a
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

Two adversarial security reviews (find → independent verification) were run
before release: round 1 confirmed and fixed 12 findings; round 2 (after the
subpath / storage-proxy / OIDC-state work) confirmed and fixed 6 more. See
[docs/SECURITY.md](docs/SECURITY.md).

[Unreleased]: https://github.com/nilsmodel/skriptor/compare/v0.4.2...HEAD
[0.4.2]: https://github.com/nilsmodel/skriptor/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/nilsmodel/skriptor/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/nilsmodel/skriptor/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/nilsmodel/skriptor/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/nilsmodel/skriptor/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/nilsmodel/skriptor/releases/tag/v0.1.0
