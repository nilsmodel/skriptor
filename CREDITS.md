# Credits & Attribution

Skriptor stands on the shoulders of an excellent open-source ecosystem. This
file acknowledges the major components Skriptor depends on or ships alongside,
together with their license identifiers and project links. Skriptor itself is
distributed under the **Apache License 2.0** (see [LICENSE](LICENSE) and
[NOTICE](NOTICE)).

License identifiers below use [SPDX](https://spdx.org/licenses/) short names and
were verified against each project's upstream license and package metadata.
Licenses that are not on the SPDX License List (Redis' RSALv2, NVIDIA's
proprietary terms) are written as SPDX `LicenseRef-*` references.
Versions are pinned in `backend/pyproject.toml` (Python) and
`frontend/package.json` (JavaScript); the exact revision you build determines
the authoritative license text, so always consult the version you ship.

---

## Transcription & machine-learning stack (Celery worker)

| Component | License (SPDX) | Project |
|---|---|---|
| WhisperX | `BSD-2-Clause` | https://github.com/m-bain/whisperX |
| faster-whisper | `MIT` | https://github.com/SYSTRAN/faster-whisper |
| CTranslate2 | `MIT` | https://github.com/OpenNMT/CTranslate2 |
| pyannote.audio | `MIT` | https://github.com/pyannote/pyannote-audio |
| PyTorch (torch, torchaudio) | `BSD-3-Clause` | https://github.com/pytorch/pytorch |
| TorchCodec (pyannote.audio's audio decoder; uses the system FFmpeg libraries) | `BSD-3-Clause` | https://github.com/pytorch/torchcodec |
| HuggingFace Transformers | `Apache-2.0` | https://github.com/huggingface/transformers |
| kernels (transformers dependency; its Hub kernels are switched off) | `Apache-2.0` | https://github.com/huggingface/kernels |
| pandas | `BSD-3-Clause` | https://github.com/pandas-dev/pandas |
| NLTK | `Apache-2.0` | https://github.com/nltk/nltk |
| ONNX Runtime | `MIT` | https://github.com/microsoft/onnxruntime |
| OmegaConf (whisperx dependency) | `BSD-3-Clause` | https://github.com/omry/omegaconf |
| PyAV (`av`, faster-whisper dependency; its PyPI wheels bundle FFmpeg libraries) | `BSD-3-Clause` (bundled FFmpeg: `LGPL-2.1-or-later` / `GPL-2.0-or-later`, build-dependent) | https://github.com/PyAV-Org/PyAV |
| FFmpeg (invoked as an external binary for decoding/validation) | `LGPL-2.1-or-later` / `GPL-2.0-or-later` (build-dependent) | https://ffmpeg.org/legal.html |

> Diarization uses the `pyannote/speaker-diarization-community-1` model by
> default. The **model weights** are distributed by their authors on the
> HuggingFace Hub under their own gated terms — you must accept those terms with
> your HuggingFace account and supply a read token to enable diarization. Model
> licenses are separate from the code licenses listed above.

## Backend / API (FastAPI BFF)

| Component | License (SPDX) | Project |
|---|---|---|
| FastAPI | `MIT` | https://github.com/fastapi/fastapi |
| Starlette | `BSD-3-Clause` | https://github.com/encode/starlette |
| Uvicorn | `BSD-3-Clause` | https://github.com/encode/uvicorn |
| Pydantic / pydantic-settings | `MIT` | https://github.com/pydantic/pydantic |
| SQLAlchemy | `MIT` | https://github.com/sqlalchemy/sqlalchemy |
| Alembic | `MIT` | https://github.com/sqlalchemy/alembic |
| psycopg (3) | `LGPL-3.0-or-later` | https://github.com/psycopg/psycopg |
| Celery | `BSD-3-Clause` | https://github.com/celery/celery |
| tzdata (IANA time zone data for `zoneinfo`) | `Apache-2.0` | https://github.com/python/tzdata |
| redis-py (client) | `MIT` | https://github.com/redis/redis-py |
| PyJWT | `MIT` | https://github.com/jpadilla/pyjwt |
| pwdlib | `MIT` | https://github.com/frankie567/pwdlib |
| argon2-cffi (Argon2id backend used by pwdlib) | `MIT` | https://github.com/hynek/argon2-cffi |
| Argon2 reference implementation | `Apache-2.0` / `CC0-1.0` (dual) | https://github.com/P-H-C/phc-winner-argon2 |
| pyotp (TOTP) | `MIT` | https://github.com/pyauth/pyotp |
| httpx | `BSD-3-Clause` | https://github.com/encode/httpx |
| MinIO Python SDK (`minio`) | `Apache-2.0` | https://github.com/minio/minio-py |
| structlog | `MIT` / `Apache-2.0` (dual) | https://github.com/hynek/structlog |
| prometheus-client | `Apache-2.0` | https://github.com/prometheus/client_python |
| python-multipart | `Apache-2.0` | https://github.com/Kludex/python-multipart |
| email-validator | `Unlicense` (public domain) | https://github.com/JoshData/python-email-validator |

## Frontend (React SPA)

| Component | License (SPDX) | Project |
|---|---|---|
| React / react-dom | `MIT` | https://github.com/facebook/react |
| react-router / react-router-dom | `MIT` | https://github.com/remix-run/react-router |
| Vite | `MIT` | https://github.com/vitejs/vite |
| TypeScript | `Apache-2.0` | https://github.com/microsoft/TypeScript |
| Vitest | `MIT` | https://github.com/vitest-dev/vitest |
| Testing Library (`@testing-library/*`) | `MIT` | https://github.com/testing-library |

## Project website (`site/`)

| Component | License (SPDX) | Project |
|---|---|---|
| Instrument Serif (the latin subset in `site/assets/fonts/`, with its licence in `OFL.txt`) | `OFL-1.1` | https://github.com/Instrument/instrument-serif |

## Infrastructure services (run UNMODIFIED)

These are **separate network services**. Skriptor does not link against them or
embed their source; it talks to them over the network (SQL, RESP, S3 HTTP, HTTP,
OIDC). They are pulled as their upstream official images and are not modified;
MinIO, whose upstream images are no longer published, is installed unmodified
from Alpine Linux's packages.

| Service | Image | License (SPDX) | Project |
|---|---|---|---|
| PostgreSQL | `postgres` 17.x, Alpine (tag+digest-pinned) | `PostgreSQL` | https://www.postgresql.org/about/licence/ |
| Redis server | `redis` 7.4.x, Alpine (tag+digest-pinned) | `LicenseRef-RSALv2` **or** `SSPL-1.0` (dual, source-available) | https://redis.io/legal/licenses/ |
| MinIO server | `skriptor/minio`: Alpine Linux package `minio` (RELEASE.2025-10-15T17-29-55Z), built by `minio/Dockerfile` | `AGPL-3.0-only` | https://github.com/minio/minio |
| MinIO client `mc` | `skriptor/minio`: Alpine Linux package `minio-client` (`mcli`, linked as `mc`); also in `skriptor/backup` | `AGPL-3.0-only` | https://github.com/minio/mc |
| Caddy | `caddy` 2.x, Alpine (tag+digest-pinned) | `Apache-2.0` | https://github.com/caddyserver/caddy |
| Keycloak | `quay.io/keycloak/keycloak` 26.x (tag+digest-pinned) | `Apache-2.0` | https://github.com/keycloak/keycloak |
| Prometheus | `prom/prometheus` 3.x LTS (tag+digest-pinned) | `Apache-2.0` | https://github.com/prometheus/prometheus |

## GPU worker base image (NVIDIA, proprietary terms — `gpu` profile only)

The optional GPU worker (`backend/Dockerfile.gpu`, Compose profile `gpu`) is
built `FROM` NVIDIA's NGC PyTorch container. This repository contains only the
Dockerfile and ships **no NVIDIA software**; the base image is pulled from NGC
by whoever builds the `gpu` profile. The resulting `skriptor/worker-gpu` image
therefore *contains* NVIDIA components (CUDA toolkit and libraries, cuDNN,
NVIDIA's PyTorch build) that remain under NVIDIA's terms — Skriptor's
Apache-2.0 license does not apply to them. CTranslate2 is compiled against that
CUDA toolkit inside the image.

| Component | Image | License | Terms |
|---|---|---|---|
| NGC PyTorch container | `nvcr.io/nvidia/pytorch:25.10-py3` (digest-pinned) | `LicenseRef-NVIDIA-SLA` — NVIDIA Software License Agreement + Product-Specific Terms for NVIDIA AI Products (proprietary) | https://catalog.ngc.nvidia.com/orgs/nvidia/containers/pytorch |
| CUDA Toolkit (inside the NGC image) | — | `LicenseRef-NVIDIA-CUDA-EULA` (proprietary) | https://docs.nvidia.com/cuda/eula/index.html |

By pulling and using the NGC container you accept the End User License
Agreement and Product-Specific Terms linked from its NGC catalog page. Build
and run the GPU image for your own deployment; do **not** push it to a public
registry or hand it to third parties without first reviewing NVIDIA's
redistribution conditions (the CUDA EULA, for example, only allows
redistributing the runtime components listed in its Attachment A, as part of
an application with material additional functionality). The CPU images
(`backend/Dockerfile`) are not built on NGC.

---

## Why Skriptor can be licensed Apache-2.0

Skriptor's **own source code** (the `backend/` FastAPI BFF + Celery worker, the
`frontend/` React SPA, and the deployment glue) is licensed under Apache-2.0.
That is compatible with everything above, for two distinct reasons:

**1. Libraries linked into Skriptor are all permissive (or LGPL used unmodified).**
The Python and JavaScript libraries Skriptor imports are `MIT`, `BSD-2-Clause`,
`BSD-3-Clause`, `Apache-2.0`, `Unlicense`, or `ISC` (plus, transitively, `MIT-0`
and `PSF-2.0`) — all permissive and Apache-2.0 compatible. The only file-level-copyleft
transitive dependency is **certifi** (`MPL-2.0`, the CA bundle pulled in by
httpx and minio), which is used unmodified.
The one weak-copyleft library is **psycopg (LGPL-3.0)**: Skriptor imports it as
an unmodified library and does not distribute a modified version of it, which is
exactly the use the LGPL permits without affecting the license of the calling
application. **FFmpeg** is likewise not linked into Skriptor's code; it is
invoked as a standalone external binary (a separate process), so its license
applies to FFmpeg itself, not to Skriptor. The FFmpeg libraries bundled in
PyAV's wheels (installed as a faster-whisper dependency) are likewise
unmodified third-party binaries; they are not part of Skriptor's source.

**2. AGPL / source-available components are separate network services, not part of Skriptor's code.**
**MinIO** is licensed `AGPL-3.0-only`. Skriptor uses MinIO **unmodified**, as a
standalone S3-compatible object-storage service installed from Alpine Linux's
`minio` package (MinIO's upstream images are no longer published), reached
only over the S3 HTTP API via the Apache-2.0-licensed
MinIO **Python client**. Skriptor contains no MinIO source code and ships no
modified MinIO binary. Under the AGPL, the copyleft obligation attaches to
*conveying MinIO or a modified version of it* — it does not reach across a
network boundary to a client that merely calls MinIO's API. If you modify MinIO
itself and offer it to users over a network, AGPL-3.0 §13 obliges *you* to offer
*that* modified MinIO's source; that obligation is on the MinIO deployment, not
on Skriptor. The same "unmodified, separate service, network API only" reasoning
applies to **Redis** (whose 7.4 image is source-available under RSALv2/SSPLv1 —
we neither redistribute the Redis binary nor build a product *out of* Redis) and
to **PostgreSQL, Caddy, and Keycloak**.

In short: aggregating independently-licensed services into a Compose stack, and
talking to them over the network, is *aggregation and use*, not *derivation*.
It does not relicense Skriptor's own Apache-2.0 code.

**Operator note.** This section explains why *distributing Skriptor's source* is
unencumbered. It is **not** legal advice about *your* deployment. If you modify
MinIO or Redis, or redistribute their images/binaries yourself, review those
projects' licenses (AGPL-3.0, RSALv2/SSPLv1) for the obligations that then apply
to *you*. The same holds for the built `skriptor/worker-gpu` image, which
contains NVIDIA software under NVIDIA's terms (see above). When in doubt,
consult counsel.

---

## Model & data notices

- Whisper ASR models and pyannote diarization models are downloaded at runtime
  from the HuggingFace Hub and cached locally; each carries its own model card
  and license/usage terms that you accept via your HuggingFace account.
- The repository ships **neutral placeholder logos** (`frontend/public/logo.svg`,
  `logo-dark.svg`) under the same Apache-2.0 license. If you rebrand with your own
  organization's logo/wordmark, those assets remain your property and are **not**
  covered by this project's license — see the README "Configuration" section.

---

## Acknowledgements

Running WhisperX on NVIDIA Blackwell (GB10 / DGX Spark, aarch64 + CUDA 13) has a
few sharp edges — no official CUDA `ctranslate2` wheel for aarch64, and the NGC
PyTorch base no longer ships `torchaudio`. The following community projects blazed
the trail and were valuable references for the GPU image (`backend/Dockerfile.gpu`):

- **whisperx-blackwell** — https://github.com/Mekopa/whisperx-blackwell
- **whisperx-gb10** — https://github.com/WillIsback/whisperx-gb10

Skriptor's GPU image targets a newer stack (NGC PyTorch `25.10`, CUDA 13, torch 2.9)
and so builds CTranslate2 from source for Blackwell and pins a torch-2.9-ABI
`torchaudio` rather than applying their torch-2.6 source patches, but the diagnosis
of the torch/torchaudio/arch pitfalls owes a lot to their work. Thank you.
