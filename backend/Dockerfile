# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
#
# Multi-stage, hardened image for the Skriptor backend.
#
#   target=api     -> slim FastAPI/BFF image (no ML stack)
#   target=worker  -> Celery worker with torch + whisperx + ffmpeg
#
# The torch variant is selected at build time (the index must carry TORCH_SPEC's versions):
#   CPU (dev / Apple Silicon):  --build-arg TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
#   CUDA (x86_64):              --build-arg TORCH_INDEX_URL=https://download.pytorch.org/whl/cu132
#   (the DGX Spark, aarch64 + Blackwell, uses Dockerfile.gpu instead — see docs/GPU.md)
#
# The syntax line pins the BuildKit frontend that parses this file by its multi-arch
# index digest, like the base image. Dependabot does not read that line: bump tag and
# digest together by hand (docs/OPERATIONS.md, "Image-Pinning").

# --------------------------------------------------------------------------- #
# Base: virtualenv + base (non-ML) dependencies. Shared by api and worker.
# --------------------------------------------------------------------------- #
# Literal tag@digest (no ARG) so Dependabot can read and bump it.
FROM python:3.13.18-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS base

# Debian security updates the upstream image has not been rebuilt with yet. The
# digest pins the base; this layer only upgrades installed packages, nothing new.
# A cached layer keeps the packages of the day it was built: a new value of
# OS_UPGRADE_CACHE_BUST runs it again (CI: the run ID; compose: .env, default 0;
# docs/OPERATIONS.md, "Sicherheitsupdates beim Neubau").
ARG OS_UPGRADE_CACHE_BUST=0
RUN echo "OS upgrade ${OS_UPGRADE_CACHE_BUST}" \
    && apt-get update && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

RUN python -m venv "$VIRTUAL_ENV"
WORKDIR /app

# Dependency layer — cached on pyproject.toml + requirements.lock. The lock pins the
# full base dependency tree with SHA-256 hashes (wheels for linux amd64 + arm64;
# regenerate with `make lock`); pip rejects anything unpinned, unhashed or sdist.
# pip itself comes from the digest-pinned base image. The stub package lets the
# later `pip install` of the project resolve it without the real source.
COPY pyproject.toml requirements.lock ./
RUN --mount=type=cache,target=/root/.cache/pip \
    mkdir -p app && touch app/__init__.py && \
    pip install --require-hashes --only-binary=:all: -r requirements.lock

# --------------------------------------------------------------------------- #
# API image
# --------------------------------------------------------------------------- #
FROM base AS api

# Real source, then (re)install the package itself only (deps already present).
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
# pip check fails the build when requirements.lock lacks or contradicts a
# dependency of pyproject.toml (stale lock: run `make lock`).
RUN --mount=type=cache,target=/root/.cache/pip pip install --no-deps . && pip check
# The runtime installs nothing: drop pip from the venv and the base image, so the
# image ships none of pip's vendored libraries (image scans flag those).
RUN pip uninstall -y pip && /usr/local/bin/python -m pip uninstall -y pip

# Non-root runtime user. /var/cache/wx is the disk-backed staging dir for
# proxy-mode uploads, /var/lib/skriptor/journal the erasure journal of the
# maintenance service (named volumes mount there; seed them with app ownership).
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid 10001 --no-create-home --home /app app \
    && mkdir -p /var/cache/wx /var/lib/skriptor/journal \
    && chown -R app:app /app /opt/venv /var/cache/wx /var/lib/skriptor
USER app

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/healthz', timeout=3).status==200 else 1)"]

# Honour X-Forwarded-* only from private (Docker-network) peers, never '*'.
# uvicorn reads FORWARDED_ALLOW_IPS because --forwarded-allow-ips is not passed;
# override it via the container environment (e.g. docker-compose.override.yml).
ENV FORWARDED_ALLOW_IPS="10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.1,fd00::/8,::1"
# On SIGTERM uvicorn lets in-flight requests (proxy uploads) finish, but cancels them
# after this many seconds; the lifespan shutdown (app/main.py) then waits for their
# cleanup. Keep both together below the api's stop_grace_period in docker-compose.yml,
# or Docker's SIGKILL skips that cleanup (docs/OPERATIONS.md, "Drain").
ENV UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN=60
# --no-access-log: uvicorn would log the client IP and the full URL with its query
# string; the app writes its own request line without them (app/request_log.py).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", \
     "--no-access-log"]

# --------------------------------------------------------------------------- #
# Worker image (torch + whisperx + ffmpeg)
# --------------------------------------------------------------------------- #
FROM base AS worker

ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
# The torch stack in place of whisperx's own pins (torch~=2.8.0, torchaudio~=2.8.0,
# torchvision~=0.23.0, torchcodec<0.8), which whisperx is installed without (below).
# torchaudio 2.11.1 and torchcodec >= 0.12 load with every torch from 2.11 on;
# torchcodec is pyannote's decoder, torchvision and triton are not used. Same value
# as the worker's build args in docker-compose.yml (tests/test_dependency_lock.py).
ARG TORCH_SPEC="torch==2.15.0 torchaudio==2.11.1 torchcodec==0.17.0"

# ffmpeg is required by whisperx (audio decoding) and by our validation stage.
# The apt lists live in a cache mount (not in the final image), so we must NOT
# delete them here — doing so corrupts the cache and breaks later builds.
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends ffmpeg

# The torch stack from the variant-specific index BEFORE the ML stack, so the
# stack resolves against the already-installed build. Only these wheels: torch's own
# dependencies come from PyPI with the next step, as everything else (the index's
# copies lag behind, e.g. setuptools 78.1.0 with GHSA-5rjg-fvgr-3xxf).
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --no-deps --index-url "${TORCH_INDEX_URL}" ${TORCH_SPEC}

# The ML stack, as in Dockerfile.gpu: whisperx with --no-deps, because its torch pins
# would replace the torch stack above. Its runtime dependencies are the rest of the
# [worker] extra, resolved against the installed torch stack (with torch's own
# dependencies); TORCH_SPEC as constraints makes a dependency that wants another
# torch fail the build instead of swapping it.
RUN --mount=type=cache,target=/root/.cache/pip \
    python -c "import tomllib; w = tomllib.load(open('pyproject.toml', 'rb'))['project']['optional-dependencies']['worker']; print(*(d for d in w if not d.startswith('whisperx==')), sep='\n')" > /tmp/worker.txt \
 && printf '%s\n' ${TORCH_SPEC} > /tmp/torch.txt \
 && pip install -r /tmp/worker.txt -c /tmp/torch.txt \
 && pip install --no-deps whisperx==3.8.7rc1 \
 && rm /tmp/worker.txt /tmp/torch.txt

# Fails the build when the [worker] extra no longer covers a runtime dependency of
# whisperx (or of anything else): pip check, minus whisperx's torch-stack pins that
# TORCH_SPEC replaces on purpose.
RUN { pip check || true; } \
  | grep -vE '^(No broken requirements found\.|whisperx [^ ]+ (has requirement (torch|torchaudio|torchvision|torchcodec)[^a-z0-9_.-].*, but you have .*|requires (torchvision|triton), which is not installed\.))$' \
  | { ! grep .; }

# Imports the stack with this torch: transformers.Pipeline is a lazy attribute
# (WhisperX's batched ASR subclasses it), the torchaudio bundle is the English
# alignment model, torchcodec pyannote's decoder. Nothing is downloaded.
RUN python -c "\
import torch, torchaudio, torchcodec.decoders, transformers, pyannote.audio, \
    whisperx, whisperx.asr, whisperx.alignment, whisperx.diarize; \
transformers.Pipeline; torchaudio.pipelines.WAV2VEC2_ASR_BASE_960H; \
print('torch', torch.__version__, '| torchaudio', torchaudio.__version__, \
      '| torchcodec', torchcodec.__version__, '| transformers', transformers.__version__)"

# Pre-download NLTK tokenizer data used by whisperx alignment into a system path
# on nltk's search list, so no runtime download (works read-only / offline).
# Without it the build fails, as in Dockerfile.gpu: whisperx's runtime download would
# fail the same way, and every job would lose its word timestamps (align_skipped).
# nltk refuses to download through an HTTP(S) proxy; NLTK_ALLOW_PROXIED_URLOPEN=1
# (compose: .env) lets it use one the operator trusts. The empty default is spelled ""
# (the same for Docker): Semgrep's Dockerfile parser skips the RUN after a bare `=`.
ARG NLTK_ALLOW_PROXIED_URLOPEN=""
RUN python -m nltk.downloader -d /usr/local/share/nltk_data punkt punkt_tab \
 && python -c "import nltk; nltk.data.find('tokenizers/punkt'); nltk.data.find('tokenizers/punkt_tab/english/')"

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
RUN --mount=type=cache,target=/root/.cache/pip pip install --no-deps .
# The runtime installs nothing: drop pip from the venv and the base image, as in the
# api image, so the image ships none of pip's vendored libraries (image scans flag those).
RUN pip uninstall -y pip && /usr/local/bin/python -m pip uninstall -y pip

# Model cache dir (persisted via a named volume in compose).
RUN mkdir -p /models && \
    groupadd --gid 10001 app && useradd --uid 10001 --gid 10001 --no-create-home --home /app app && \
    chown -R app:app /app /opt/venv /models
USER app

# HOME points at the writable models volume so any nltk/HF runtime cache write
# (default dir is ~/…) lands on a writable path, not the read-only rootfs.
ENV HOME=/models \
    HF_HOME=/models/huggingface \
    TORCH_HOME=/models/torch \
    XDG_CACHE_HOME=/models/cache \
    NLTK_DATA=/usr/local/share/nltk_data:/models/nltk_data \
    TMPDIR=/models/tmp
# Multi-GB uploads are staged under TMPDIR (disk-backed models volume), NOT the
# memory-backed /tmp tmpfs — avoids RAM exhaustion / OOM on large media.

# Overridden in compose; concurrency=1 keeps the model warm and 1:1 with the GPU.
CMD ["celery", "-A", "app.transcription.celery_app.celery_app", "worker", \
     "--pool=prefork", "--concurrency=1", \
     "-Q", "transcription", "-n", "worker@%h", "--loglevel=INFO"]
