[English](../GPU.md) · **Deutsch** · [Français](../fr/GPU.md)

# GPU-Betrieb auf der NVIDIA DGX Spark (GB10 Grace-Blackwell)

Wie **Skriptor** seinen Transkriptions-Worker auf der DGX Spark GPU-beschleunigt.

**Kurzfassung:** Auf der DGX Spark (ARM64/aarch64 + Blackwell-GPU, `sm_121`) läuft fast alles
nativ — **außer CTranslate2**, dem ASR-Backend hinter faster-whisper/WhisperX. Dafür gibt es
**kein offizielles CUDA-Wheel für aarch64** (Stand CTranslate2 4.8.1, Mitte 2026), also muss es
mit CUDA aus dem Quellcode gebaut werden. Genau das macht [`backend/Dockerfile.gpu`](../../backend/Dockerfile.gpu).

## Brauche ich `Mekopa/whisperx-blackwell`?

Teilweise — **für genau eine Sache: eine CUDA-fähige CTranslate2-Version.** Ohne die fällt die
Transkription auf der DGX Spark still auf CPU zurück (langsam). Alles andere ist inzwischen nativ:

| Komponente | Stand Mitte 2026 auf DGX Spark |
|---|---|
| **PyTorch** | ✅ nativ über `--index-url https://download.pytorch.org/whl/cu130` (aarch64/CUDA 13). Der Default-`pip install torch` schlägt fehl (`libcudart.so.12`). |
| **torchaudio** | ✅ PyPI-Wheel `torchaudio==2.9.1` (aarch64) lädt gegen NGC-torch 2.9.0a0 — aber nur mit `--no-deps`, sonst verdrängt sein `torch==2.9.1`-Pin den NGC-Torch. NGC 25.10 bringt **selbst keins** mehr mit. **NGC 25.12 vermeiden.** Details in der Tabelle unten. |
| **pyannote.audio** (Diarization) | ✅ läuft, sobald torch-CUDA läuft. |
| **CTranslate2** (ASR) | ❌ **kein offizielles aarch64-CUDA-Wheel** → aus dem Quellcode mit CUDA bauen (oder Community-Binary). |

Die `sm_121→sm_90`-Spoofs und torchaudio-`.abs()`-Patches, die `whisperx-blackwell` mitbringt,
waren CUDA-12.8-Workarounds und sind unter **CUDA 13 nicht mehr nötig**. Deshalb basiert unser
GPU-Image auf einem CUDA-13-NGC-Container und baut nur CTranslate2 nach — schlanker als das Fork-Repo.

## Wie dieses Projekt es löst

`backend/Dockerfile.gpu`:
- Basis: `nvcr.io/nvidia/pytorch:25.10-py3` (CUDA 13, Blackwell-fähiges torch, aarch64).
- Baut **CTranslate2 mit CUDA** aus dem Quellcode (`-DWITH_CUDA=ON -DWITH_MKL=OFF -DWITH_OPENBLAS=ON
  -DOPENMP_RUNTIME=COMP`). Quelle ist der Tag `v${CT2_VERSION}`; die CI prüft, dass er noch auf den
  geprüften Commit (`want=` in `.github/workflows/ci.yml`) zeigt und kein gleichnamiger Branch
  existiert; `CT2_VERSION` und `want` nur gemeinsam ändern. Vor einem GPU-Neubau dasselbe von Hand
  (Version wie in `.env`):
  `v=$(sed -n 's/^CT2_VERSION=//p' .env); git ls-remote https://github.com/OpenNMT/CTranslate2.git "refs/heads/v${v:-4.8.1}" "refs/tags/v${v:-4.8.1}^{}"`
  muss genau eine Zeile `refs/tags/v…^{}` mit diesem Commit liefern.
- Installiert WhisperX + die Skriptor-App, ohne torch/CTranslate2 zu überschreiben: Die ML-Schicht
  (faster-whisper, pyannote.audio, transformers … samt allen Unterabhängigkeiten, die das NGC-Image
  nicht oder zu alt mitbringt) kommt gehasht und mit `--no-deps` aus `backend/requirements-gpu.lock`,
  also in genau den Versionen des Locks. Frei aufgelöst hatten neuere PyPI-Pakete (torchcodec 0.17,
  pyannote-core 6.1 …) das NGC-torch durch torch 2.15 ersetzt, danach lud torchaudio nicht mehr.
  Der Lock ersetzt auch NGC-Pakete, die die Basis-Installation (`pip install .`) behält, weil sie
  deren offene Anforderungen erfüllen: solche, die für den ML-Stack zu alt sind (numpy für
  pyannote-metrics, regex und safetensors für transformers 5, idna für httpx2), und solche mit
  bekannten Schwachstellen (urllib3, certifi, anyio, filelock, fsspec, requests, protobuf, Pillow,
  msgpack). Er enthält außerdem `kernels` (auch in `[worker]` gepinnt) und dessen Abhängigkeit
  `tomlkit`: transformers deklariert `kernels` ab 5.25 als Abhängigkeit, und `from_pretrained` wirft
  ohne es einen Fehler, solange die Hub-Kernels nicht abgeschaltet sind; da `--no-deps` eine
  fehlende Abhängigkeit durchlässt, würde ein Worker ohne diesen Schalter dann das Wort-Alignment
  mit nur einer Warnung überspringen, und zwar für jede Sprache, die über ein Wav2Vec2-Modell von
  Hugging Face aligniert wird (alle außer en, fr, de, es und it). Beide Worker setzen
  `USE_HUB_KERNELS=NO`, damit transformers keine kompilierten Kernels aus Repositories des Hub holt
  und die Modelle auf dem eigenen torch-Code von transformers laufen (OPERATIONS.md, „Telemetrie der
  Worker“). Die CI prüft den Lock mit pip-audit und seine Hashes gegen PyPI; pip-audit akzeptiert
  nur die nicht erreichbaren Advisories aus SECURITY.md, „Bekannte Einschränkungen“, jeweils nur,
  solange der Lock die betroffene Version pinnt.
  Pins nur gemeinsam mit `[worker]` in `pyproject.toml` ändern (ein Test prüft das, auch den
  whisperx-Pin im `Dockerfile.gpu`), dann `make lock-gpu`: Es holt die Hashes aller Pins neu von
  PyPI, eine geänderte Version bekommt also die ihres eigenen Releases. Weil `--no-deps` nichts
  auflöst, prüft pip auch nicht, ob die Abhängigkeiten zusammenpassen: Vorher gegen die Paketliste
  des NGC-Images abgleichen (Versionen, die NGC zu alt mitbringt, gehören in den Lock), danach auf
  der Spark bauen und einen Auftrag mit Alignment und Diarization laufen lassen.
- Endet mit einem **Smoke-Test**, der den kompletten Stack importiert (inkl. `transformers.Pipeline`
  und `ffprobe`) — Dependency-Brüche lassen so den *Build* scheitern, nicht erst den ersten Job.

Der CPU-Worker (`backend/Dockerfile`) installiert whisperx ebenfalls mit `--no-deps`, aber ohne
Lock: Den torch-Stack gibt `TORCH_SPEC` vor (torch 2.15.0, torchaudio 2.11.1, torchcodec 0.17.0 aus
dem CPU-Index), den Rest von `[worker]` löst pip dagegen auf, und ein `pip check` im Build schlägt
fehl, wenn `[worker]` eine Laufzeit-Abhängigkeit von whisperx nicht abdeckt. Beide Worker teilen die
ML-Pins aus `[worker]`, nicht aber torch (NGC-torch 2.9 hier, torch 2.15 dort): Ein Lauf des
CPU-Workers sagt nichts darüber, ob der GPU-Worker mit einem neuen Pin noch läuft.

> **GPU-Architektur (wichtige Stolperfalle).** CTranslate2 4.8.1 konfiguriert CUDA über das
> *veraltete* `FindCUDA`-Modul (CMP0146-Warnung). Das ignoriert `CMAKE_CUDA_ARCHITECTURES` und
> nutzt stattdessen `CUDA_ARCH_LIST` → `cuda_select_nvcc_arch_flags`. Dieser Helfer versteht nur
> **einstellige** Compute-Capabilities und kennt nichts jenseits von Ampere — ein zweistelliger
> Wert wie `12.0` wird als „Unknown CUDA Architecture Name" abgelehnt, und ohne Angabe autodetektiert
> er eine „common"-Liste mit `compute_53`, das **CUDA 13 nicht mehr unterstützt**
> (`nvcc fatal: Unsupported gpu architecture 'compute_53'`). Deshalb bauen wir für die höchste
> emittierbare Arch — **Hopper (`9.0`) plus PTX** (`CUDA_ARCH_LIST=9.0+PTX`). Der CUDA-Treiber
> JIT-kompiliert die `compute_90`-PTX beim ersten Kernel-Load vorwärts auf die Blackwell-GPU des
> Spark (`sm_120`/`sm_121`); der JIT-Cache liegt unter `/models`. Große GEMMs laufen ohnehin über
> das Blackwell-native cuBLAS. Für andere GPUs: `--build-arg CUDA_ARCH_LIST="8.6+PTX"`.

Starten:

```bash
COMPOSE_PROFILES=gpu docker compose up -d --build       # + ggf. externe Keycloak, siehe OPERATIONS.md
```

Spätere Updates erst nach einem Drain des Workers einspielen (OPERATIONS.md, „Updates und Neustarts
ohne Jobverlust“), sonst bleibt die API bis zum Ende des laufenden Jobs aus.

Voraussetzungen auf dem Host: aktueller NVIDIA-Treiber (CUDA 13, z. B. 580.x) und das
**NVIDIA Container Toolkit** (`nvidia-ctk runtime configure`). Das Compose-Profil `gpu` reserviert
die GPU über `deploy.resources.reservations.devices`.

> ✅ **Auf Hardware verifiziert (DGX Spark, GB10).** Alle Images bauen, ASR **und** Sprechererkennung
> laufen auf der GPU. Gemessen: eine **30-Minuten-MP3 inkl. Diarization in ~2,5 Minuten** (~12× Echtzeit,
> `large-v3`, float16). Selbst nachprüfen:
> ```bash
> docker compose exec worker-gpu python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
> # -> True NVIDIA GB10
> docker compose exec worker-gpu python -c "import ctranslate2; print(ctranslate2.get_cuda_device_count())"
> # -> 1   (0 ⇒ CTranslate2 ohne CUDA gebaut, dann Build/Arch prüfen)
> ```
> CI baut dieses Image **nicht** (kein Blackwell-Runner) — Änderungen an `Dockerfile.gpu` daher immer
> auf der Zielhardware bauen.

> ⚠️ **Die Messung oben ist älter als der aktuelle Lock.** Sie gilt für den Stand vor dem Update
> auf transformers 5.24.1, nltk 3.10.4 und whisperx 3.8.7rc1 (samt den ersetzten NGC-Paketen,
> CHANGELOG, 0.3.0) und wurde nicht wiederholt. Der aktuelle `requirements-gpu.lock` mit
> transformers 5.25.1 wurde am 2026-12-22 auf der Spark geprüft, mit Transkription (`large-v3`,
> Batchgröße 16), Alignment und Diarization, alle auf der GPU: Ein 58 Sekunden langer englischer
> Testdialog zweier Stimmen lief in 7,4 Sekunden durch, ein 55 Sekunden langer niederländischer in
> 16,2 Sekunden (sein Alignment-Modell kommt von Hugging Face); bei beiden meldete der Worker
> `align_done`, jedes Wort bekam einen Zeitstempel (157 bzw. 159), und die beiden Sprecher wurden in
> den 8 Wechseln des Dialogs richtig getrennt. Der Worker überspringt ein fehlgeschlagenes Alignment
> nur mit einer Warnung; um es nach einem Update zu prüfen, einen Auftrag laufen lassen und im
> Worker-Log nach `align_done` suchen (`align_skipped` heißt, es ist fehlgeschlagen). Dabei eine
> Sprache außer en, fr, de, es und it einschließen: Nur diese fünf alignieren ohne transformers,
> über eigene Modelle von torchaudio, ein Auftrag in einer von ihnen zeigt also nicht, ob
> transformers noch funktioniert.

### Python-Abhängigkeiten auf dem NGC-Image (bitte nicht „aufräumen")

Das NGC-Image ist **kein** normales PyPI-Umfeld. Diese fünf Eingriffe im `Dockerfile.gpu` sind jeweils
durch einen echten Fehlschlag motiviert — wer sie entfernt, bricht den GPU-Worker:

| Eingriff | Warum |
|---|---|
| `ffmpeg` installieren | WhisperX ruft `ffprobe`/`ffmpeg` als Binaries auf → sonst `[Errno 2] No such file or directory: 'ffprobe'`. |
| `pip uninstall -y torchao` | NGCs torchao ist älter, als transformers erwartet; mit `transformers 4.57.6` gesehen: beim **lazy** Zugriff auf `transformers.Pipeline` importiert transformers `torchao.prototype.safetensors.safetensors_utils` → Diarization stirbt mit „Could not import module 'Pipeline'". torchao wird nicht gebraucht (Quantisierung macht CTranslate2). |
| `torchaudio==2.9.1` pinnen | NGC 25.10 liefert **gar kein** torchaudio. pyannote braucht es, pip nähme das neueste (2.11, gegen torch 2.11 gebaut) → `Could not load _torchaudio.abi3.so` gegen NGC-torch 2.9. 2.9.1 passt zur torch-2.9-ABI. |
| `whisperx` mit `--no-deps` | whisperx pinnt `torch~=2.8.0` → mit Deps `ResolutionImpossible` gegen NGC-torch 2.9. Seine Laufzeit-Abhängigkeiten (omegaconf samt `antlr4-python3-runtime`, pyannote.audio, transformers …) kommen aus dem Lock. |
| ML-Schicht aus `requirements-gpu.lock` mit `--no-deps --require-hashes` | Ohne Auflösung kann kein PyPI-Release das NGC-torch ersetzen: Frei aufgelöst hatten torchcodec 0.17, pyannote-core 6.1 … torch 2.15 nachgezogen, danach lud torchaudio nicht mehr. Eine Constraints-Datei statt des Locks hilft nicht: pip bricht mit `resolution-too-deep` ab, weil es die Metadaten von torchaudio und torchcodec nicht mit dem NGC-Vorabrelease von torch vereinbaren kann. |

Unkritisch und ignorierbar: eine `libtorchcodec_core4.so`-Ladewarnung (torchaudio fällt auf ffmpeg
zurück). `triton` wirkt in naiven Dep-Checks als fehlend — NGC liefert es als **`pytorch-triton`**;
PyPI-`triton` bitte **nicht** nachinstallieren. Ein `pip check` im fertigen Image meldet nur
Folgendes und endet deshalb mit 1 (auf der Spark am 2026-12-22 geprüft; keine betrifft
transformers, `kernels` oder `tomlkit`), alle harmlos: Metadaten-Pins, die `--no-deps` bewusst
übergeht, oder NGC-Pakete, die der Worker nicht nutzt.

- whisperx verlangt `torch~=2.8.0`, `torchaudio~=2.8.0` und `torchvision~=0.23.0` (NGC hat torch
  2.9.0a0 und torchvision 0.24.0a0): reine Metadaten-Pins, zur Laufzeit unproblematisch.
- `torchaudio 2.9.1 has requirement torch==2.9.1, but you have torch 2.9.0a0+…nv25.10`: dieselbe
  ABI, deshalb installiert der Build torchaudio mit `--no-deps`.
- `numba … requires numpy<2.4` (NGC-numba, ungenutzt).
- `nvidia-dali-cuda130 … requires packaging<=25.0`: kombu 5.7 pinnt mit `[redis]`
  `packaging==26.3`; DALI ist ungenutzt.
- `nvidia-resiliency-ext … requires pynvml`: NGCs eigener Build entfernt pynvml schon; das Paket
  ist ungenutzt.

Jede andere Zeile ist neu und vor dem Einsatz zu klären.

## Alternativen (nicht nötig — nur zur Einordnung)

1. **Community-Binary**: `assix/ctranslate2-aarch64-cuda13-binaries` (CTranslate2 4.6.0, CUDA 13,
   GB10) als Wheel in `Dockerfile.gpu` einspielen statt zu bauen.
2. **Fertiges Image**: `mekopa/whisperx-blackwell` bzw. `WillIsback/whisperx-gb10` — funktionieren
   heute, sind aber auf CUDA 12.8 / ältere Pins fixiert.

## Feintuning

- `WHISPERX_COMPUTE_TYPE=float16` (GPU-Default), größere `WHISPERX_BATCH_SIZE` (z. B. 16).
  Der Worker nimmt den Wert für jeden Auftrag ohne eigene `batch_size` (die Weboberfläche sendet
  nie eine); nach einer Änderung genügt `docker compose up -d --no-build worker-gpu` (laufende
  Aufträge vorher drainen, OPERATIONS.md, „Updates und Neustarts ohne Jobverlust (Drain)“), die API
  braucht ihn nicht. Größere Batches brauchen mehr GPU-Speicher, bei Unified Memory also Host-RAM: vor dem
  Erhöhen einen Referenzauftrag messen (siehe OPERATIONS.md, „Ressourcenlimits“).
- Größere Modelle (`large-v3`) über `WHISPERX_ALLOWED_MODELS`/`WHISPERX_DEFAULT_MODEL`.
- Mehrere GPUs: pro GPU einen Worker mit eigenem `CUDA_VISIBLE_DEVICES` und eigenem `-n`-Namen.

Quellen zur Blackwell-Lage sind in der Projekt-Recherche dokumentiert (u. a. WhisperX-Issue #1326,
CTranslate2-Build-Skripte, PyTorch-Forum zur sm_120/sm_121-Kompatibilität).
