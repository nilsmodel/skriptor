# Credits & Attribution

Skriptor stands on the shoulders of an excellent open-source ecosystem. This
file acknowledges the major components Skriptor depends on or ships alongside,
together with their license identifiers and project links. Skriptor itself is
distributed under the **Apache License 2.0** (see [LICENSE](LICENSE) and
[NOTICE](NOTICE)).

License identifiers below use [SPDX](https://spdx.org/licenses/) short names and
were verified against each project's upstream license and package metadata.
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
| HuggingFace Transformers | `Apache-2.0` | https://github.com/huggingface/transformers |
| pandas | `BSD-3-Clause` | https://github.com/pandas-dev/pandas |
| NLTK | `Apache-2.0` | https://github.com/nltk/nltk |
| ONNX Runtime | `MIT` | https://github.com/microsoft/onnxruntime |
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

## Infrastructure services (run UNMODIFIED via official container images)

These are **separate network services**. Skriptor does not link against them or
embed their source; it talks to them over the network (SQL, RESP, S3 HTTP, HTTP,
OIDC). They are pulled as their upstream official images and are not modified.

| Service | Image | License (SPDX) | Project |
|---|---|---|---|
| PostgreSQL | `postgres:17.2-alpine` | `PostgreSQL` | https://www.postgresql.org/about/licence/ |
| Redis server | `redis:7.4-alpine` | `RSALv2` **or** `SSPL-1.0` (dual, source-available) | https://redis.io/legal/licenses/ |
| MinIO server | `minio/minio` (digest-pinned) | `AGPL-3.0-only` | https://github.com/minio/minio |
| MinIO client `mc` | `minio/mc` (digest-pinned) | `AGPL-3.0-only` | https://github.com/minio/mc |
| Caddy | `caddy:2.8-alpine` | `Apache-2.0` | https://github.com/caddyserver/caddy |
| Keycloak | `quay.io/keycloak/keycloak:26.0` | `Apache-2.0` | https://github.com/keycloak/keycloak |
| Prometheus | `prom/prometheus:v2.55.1` | `Apache-2.0` | https://github.com/prometheus/prometheus |

---

## Why Skriptor can be licensed Apache-2.0

Skriptor's **own source code** (the `backend/` FastAPI BFF + Celery worker, the
`frontend/` React SPA, and the deployment glue) is licensed under Apache-2.0.
That is compatible with everything above, for two distinct reasons:

**1. Libraries linked into Skriptor are all permissive (or LGPL used unmodified).**
The Python and JavaScript libraries Skriptor imports are `MIT`, `BSD`,
`Apache-2.0`, `Unlicense`, or `ISC` — all permissive and Apache-2.0 compatible.
The one weak-copyleft library is **psycopg (LGPL-3.0)**: Skriptor imports it as
an unmodified library and does not distribute a modified version of it, which is
exactly the use the LGPL permits without affecting the license of the calling
application. **FFmpeg** is likewise not linked into Skriptor's code; it is
invoked as a standalone external binary (a separate process), so its license
applies to FFmpeg itself, not to Skriptor.

**2. AGPL / source-available components are separate network services, not part of Skriptor's code.**
**MinIO** is licensed `AGPL-3.0`. Skriptor uses MinIO **unmodified**, as a
standalone S3-compatible object-storage service pulled from MinIO's official
container image, reached only over the S3 HTTP API via the Apache-2.0-licensed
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
to *you*. When in doubt, consult counsel.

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
