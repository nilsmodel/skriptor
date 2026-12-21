**English** · [Deutsch](de/GPU.md) · [Français](fr/GPU.md)

# GPU operation on the NVIDIA DGX Spark (GB10 Grace-Blackwell)

How **Skriptor** GPU-accelerates its transcription worker on the DGX Spark.

**Summary:** On the DGX Spark (ARM64/aarch64 + Blackwell GPU, `sm_121`) almost everything runs
natively — **except CTranslate2**, the ASR backend behind faster-whisper/WhisperX. For it, there is
**no official CUDA wheel for aarch64** (as of CTranslate2 4.8.1, mid-2026), so it has to be
built from source with CUDA. That is exactly what [`backend/Dockerfile.gpu`](../backend/Dockerfile.gpu) does.

## Do I need `Mekopa/whisperx-blackwell`?

Partly — **for exactly one thing: a CUDA-capable version of CTranslate2.** Without it,
transcription on the DGX Spark silently falls back to the CPU (slow). Everything else is native by now:

| Component | Status on the DGX Spark as of mid-2026 |
|---|---|
| **PyTorch** | ✅ native via `--index-url https://download.pytorch.org/whl/cu130` (aarch64/CUDA 13). The default `pip install torch` fails (`libcudart.so.12`). |
| **torchaudio** | ✅ The PyPI wheel `torchaudio==2.9.1` (aarch64) loads against NGC torch 2.9.0a0 — but only with `--no-deps`, otherwise its `torch==2.9.1` pin displaces the NGC torch. NGC 25.10 **no longer ships one itself**. **Avoid NGC 25.12.** Details in the table below. |
| **pyannote.audio** (diarization) | ✅ runs as soon as torch CUDA runs. |
| **CTranslate2** (ASR) | ❌ **no official aarch64 CUDA wheel** → build from source with CUDA (or a community binary). |

The `sm_121→sm_90` spoofs and torchaudio `.abs()` patches that `whisperx-blackwell` ships
were CUDA 12.8 workarounds and are **no longer needed under CUDA 13**. That is why our
GPU image is based on a CUDA 13 NGC container and builds only CTranslate2 on top — leaner than the fork repo.

## How this project solves it

`backend/Dockerfile.gpu`:
- Base: `nvcr.io/nvidia/pytorch:25.10-py3` (CUDA 13, Blackwell-capable torch, aarch64).
- Builds **CTranslate2 with CUDA** from source (`-DWITH_CUDA=ON -DWITH_MKL=OFF -DWITH_OPENBLAS=ON
  -DOPENMP_RUNTIME=COMP`). The source is the tag `v${CT2_VERSION}`; CI checks that it still points to
  the verified commit (`want=` in `.github/workflows/ci.yml`) and that no branch of the same name
  exists; change `CT2_VERSION` and `want` only together. Before a GPU rebuild, do the same by hand
  (version as in `.env`):
  `v=$(sed -n 's/^CT2_VERSION=//p' .env); git ls-remote https://github.com/OpenNMT/CTranslate2.git "refs/heads/v${v:-4.8.1}" "refs/tags/v${v:-4.8.1}^{}"`
  must return exactly one line `refs/tags/v…^{}` with this commit.
- Installs WhisperX + the Skriptor app without overwriting torch/CTranslate2: the ML layer
  (faster-whisper, pyannote.audio, transformers … together with all sub-dependencies that the NGC
  image lacks or ships in too old a version) comes hashed and with `--no-deps` from
  `backend/requirements-gpu.lock`, i.e. in exactly the versions of the lock. When resolved freely,
  newer PyPI packages (torchcodec 0.17, pyannote-core 6.1 …) had replaced the NGC torch with
  torch 2.15, after which torchaudio no longer loaded.
  The lock also replaces NGC packages that the base installation (`pip install .`) keeps because
  they satisfy its open-ended requirements: those that are too old for the ML stack (numpy for
  pyannote-metrics, regex and safetensors for transformers 5, idna for httpx2), and those with
  known vulnerabilities (urllib3, certifi, anyio, filelock, fsspec, requests, protobuf, Pillow,
  msgpack). It also carries `kernels` (pinned in `[worker]` too) and its dependency `tomlkit`:
  transformers declares `kernels` as a dependency from 5.25 on, and `from_pretrained` raises without
  it unless Hub kernels are switched off; as `--no-deps` lets a missing dependency through, a worker
  started without that switch would then skip the word alignment, with only a warning, for every
  language aligned through a Hugging Face Wav2Vec2 model (all but en, fr, de, es and it). Both
  workers set `USE_HUB_KERNELS=NO`, so that transformers does not fetch compiled kernels from Hub
  repositories and models run on transformers' own torch code (OPERATIONS.md, "Worker telemetry").
  CI checks the lock with pip-audit and its hashes against PyPI; pip-audit accepts only the
  unreachable advisories listed in SECURITY.md, "Known limitations", each only while the lock pins
  the affected version.
  Change pins only together with `[worker]` in `pyproject.toml` (a test checks this, including the
  whisperx pin in `Dockerfile.gpu`), then `make lock-gpu`: it fetches the hashes of every pin anew
  from PyPI, so an edited version gets those of its own release. Because `--no-deps` resolves
  nothing, pip does not check whether the dependencies fit together either: beforehand, compare
  against the NGC image's package list (versions that NGC ships too old belong in the lock);
  afterwards, build on the Spark and run a job with alignment and diarization.
- Ends with a **smoke test** that imports the complete stack (including `transformers.Pipeline`
  and `ffprobe`) — so broken dependencies make the *build* fail rather than the first job.

The CPU worker (`backend/Dockerfile`) also installs whisperx with `--no-deps`, but without a
lock: `TORCH_SPEC` sets the torch stack (torch 2.15.0, torchaudio 2.11.1, torchcodec 0.17.0 from
the CPU index), pip resolves the rest of `[worker]` against it, and a `pip check` in the build
fails if `[worker]` does not cover a runtime dependency of whisperx. Both workers share the
ML pins from `[worker]`, but not torch (NGC torch 2.9 here, torch 2.15 there): a run of the
CPU worker says nothing about whether the GPU worker still runs with a new pin.

> **GPU architecture (important pitfall).** CTranslate2 4.8.1 configures CUDA through the
> *deprecated* `FindCUDA` module (CMP0146 warning). It ignores `CMAKE_CUDA_ARCHITECTURES` and
> uses `CUDA_ARCH_LIST` → `cuda_select_nvcc_arch_flags` instead. This helper only understands
> **single-digit** compute capabilities and knows nothing beyond Ampere — a two-digit value such
> as `12.0` is rejected as "Unknown CUDA Architecture Name", and without a value it autodetects
> a "common" list containing `compute_53`, which **CUDA 13 no longer supports**
> (`nvcc fatal: Unsupported gpu architecture 'compute_53'`). That is why we build for the highest
> arch it can emit — **Hopper (`9.0`) plus PTX** (`CUDA_ARCH_LIST=9.0+PTX`). On the first kernel
> load, the CUDA driver JIT-compiles the `compute_90` PTX forward to the Spark's Blackwell GPU
> (`sm_120`/`sm_121`); the JIT cache lives under `/models`. Large GEMMs run through the
> Blackwell-native cuBLAS anyway. For other GPUs: `--build-arg CUDA_ARCH_LIST="8.6+PTX"`.

To start:

```bash
COMPOSE_PROFILES=gpu docker compose up -d --build       # + external Keycloak if necessary, see OPERATIONS.md
```

Apply later updates only after draining the worker (OPERATIONS.md, "Updates and restarts
without losing jobs"), otherwise the API stays down until the running job has ended.

Prerequisites on the host: a current NVIDIA driver (CUDA 13, e.g. 580.x) and the
**NVIDIA Container Toolkit** (`nvidia-ctk runtime configure`). The Compose profile `gpu` reserves
the GPU via `deploy.resources.reservations.devices`.

> ✅ **Verified on hardware (DGX Spark, GB10).** All images build; ASR **and** speaker recognition
> run on the GPU. Measured: a **30-minute MP3 including diarization in ~2.5 minutes** (~12× real time,
> `large-v3`, float16). Check it yourself:
> ```bash
> docker compose exec worker-gpu python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
> # -> True NVIDIA GB10
> docker compose exec worker-gpu python -c "import ctranslate2; print(ctranslate2.get_cuda_device_count())"
> # -> 1   (0 ⇒ CTranslate2 built without CUDA, then check build/arch)
> ```
> CI does **not** build this image (no Blackwell runner) — so always build changes to
> `Dockerfile.gpu` on the target hardware.

> ⚠️ **The measurement above predates the current lock.** It applies to the version before the
> update to transformers 5.24.1, nltk 3.10.4 and whisperx 3.8.7rc1 (together with the replaced NGC
> packages, CHANGELOG, 0.3.0) and has not been repeated. The current `requirements-gpu.lock`, with
> transformers 5.25.1, was checked on the Spark on 2026-12-22, with transcription (`large-v3`, batch
> size 16), alignment and diarization all on the GPU: a 58-second English test dialogue of two
> voices finished in 7.4 seconds and a 55-second Dutch one in 16.2 seconds (its alignment model
> comes from Hugging Face); for both the worker logged `align_done`, every word got a timestamp (157
> and 159) and the two speakers were told apart correctly in the dialogue's 8 turns. The worker
> skips a failed alignment with only a warning, so to check it after an update, run a job and look
> for `align_done` in the worker log (`align_skipped` means it failed). Include a language other
> than en, fr, de, es and it: only those five align without transformers, through torchaudio's own
> models, so a job in one of them does not show whether transformers still works.

### Python dependencies on the NGC image (please do not "tidy up")

The NGC image is **not** a normal PyPI environment. Each of these five interventions in
`Dockerfile.gpu` is motivated by a real failure — if you remove them, you break the GPU worker:

| Intervention | Why |
|---|---|
| Install `ffmpeg` | WhisperX calls `ffprobe`/`ffmpeg` as binaries → otherwise `[Errno 2] No such file or directory: 'ffprobe'`. |
| `pip uninstall -y torchao` | NGC's torchao is older than transformers expects; seen with `transformers 4.57.6`: on **lazy** access to `transformers.Pipeline`, transformers imports `torchao.prototype.safetensors.safetensors_utils` → diarization dies with "Could not import module 'Pipeline'". torchao is not needed (CTranslate2 does the quantisation). |
| Pin `torchaudio==2.9.1` | NGC 25.10 does not ship torchaudio **at all**. pyannote needs it; pip would take the newest (2.11, built against torch 2.11) → `Could not load _torchaudio.abi3.so` against NGC torch 2.9. 2.9.1 matches the torch 2.9 ABI. |
| `whisperx` with `--no-deps` | whisperx pins `torch~=2.8.0` → with deps, `ResolutionImpossible` against NGC torch 2.9. Its runtime dependencies (omegaconf together with `antlr4-python3-runtime`, pyannote.audio, transformers …) come from the lock. |
| ML layer from `requirements-gpu.lock` with `--no-deps --require-hashes` | Without resolution, no PyPI release can replace the NGC torch: when resolved freely, torchcodec 0.17, pyannote-core 6.1 … had pulled in torch 2.15, after which torchaudio no longer loaded. A constraints file instead of the lock does not help: pip aborts with `resolution-too-deep` because it cannot reconcile the metadata of torchaudio and torchcodec with NGC's pre-release of torch. |

Harmless and safe to ignore: a `libtorchcodec_core4.so` load warning (torchaudio falls back to
ffmpeg). `triton` appears to be missing in naive dependency checks — NGC ships it as
**`pytorch-triton`**; please do **not** install PyPI `triton` on top. A `pip check` in the finished
image reports only the following and therefore exits with 1 (checked on the Spark on 2026-12-22;
none of them concerns transformers, `kernels` or `tomlkit`), all harmless: metadata pins that
`--no-deps` deliberately skips, or NGC packages that the worker does not use.

- whisperx requires `torch~=2.8.0`, `torchaudio~=2.8.0` and `torchvision~=0.23.0` (NGC has torch
  2.9.0a0 and torchvision 0.24.0a0): pure metadata pins, no problem at runtime.
- `torchaudio 2.9.1 has requirement torch==2.9.1, but you have torch 2.9.0a0+…nv25.10`: the same
  ABI, which is why the build installs torchaudio with `--no-deps`.
- `numba … requires numpy<2.4` (NGC numba, unused).
- `nvidia-dali-cuda130 … requires packaging<=25.0`: kombu 5.7 with `[redis]` pins
  `packaging==26.3`; DALI is unused.
- `nvidia-resiliency-ext … requires pynvml`: NGC's own build already removes pynvml; the package
  is unused.

Any other line is new and must be investigated before deployment.

## Alternatives (not needed — for context only)

1. **Community binary**: install `assix/ctranslate2-aarch64-cuda13-binaries` (CTranslate2 4.6.0,
   CUDA 13, GB10) as a wheel in `Dockerfile.gpu` instead of building it.
2. **Ready-made image**: `mekopa/whisperx-blackwell` or `WillIsback/whisperx-gb10` — they work
   today but are fixed to CUDA 12.8 / older pins.

## Tuning

- `WHISPERX_COMPUTE_TYPE=float16` (GPU default), a larger `WHISPERX_BATCH_SIZE` (e.g. 16).
  The worker uses the value for every job without its own `batch_size` (the web interface never
  sends one); after a change, `docker compose up -d --no-build worker-gpu` is enough (drain running
  jobs first, OPERATIONS.md, "Updates and restarts without losing jobs (Drain)"); the API does
  not need the value. Larger batches need more GPU memory, i.e. host RAM with unified memory: measure
  a reference job before increasing the batch size (see OPERATIONS.md, "Resource limits").
- Larger models (`large-v3`) via `WHISPERX_ALLOWED_MODELS`/`WHISPERX_DEFAULT_MODEL`.
- Multiple GPUs: one worker per GPU, each with its own `CUDA_VISIBLE_DEVICES` and its own `-n` name.

Sources on the Blackwell situation are documented in the project research (including WhisperX
issue #1326, CTranslate2 build scripts, the PyTorch forum on sm_120/sm_121 compatibility).
