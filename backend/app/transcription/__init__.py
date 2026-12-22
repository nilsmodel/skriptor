"""Transcription: Celery app, task, WhisperX pipeline and artifact writers.

Telemetry opt-outs of the ML stack, set before any of it is imported (whisperx,
pyannote and huggingface_hub are imported lazily by the modules of this
package). Compose sets the same variables for both workers (``*worker_env``);
these defaults cover a worker started any other way. ``setdefault``: an
operator's explicit value wins.

- ``PYANNOTE_METRICS_ENABLED=false``: pyannote.audio 4.0.7 sends usage metrics
  (model and pipeline initialisation; per diarisation the audio duration and
  the speaker counts) to ``otel.pyannote.ai`` by default
  (``pyannote/audio/telemetry``); every value but ``true``/``1`` switches it
  off. Not only diarisation uses pyannote: WhisperX can use a pyannote model for
  voice activity detection, too.
- ``OTEL_SDK_DISABLED=true``: the OpenTelemetry SDK (a pyannote dependency;
  1.45.3 in the GPU lock, the CPU worker resolves it at build time) then hands
  out no-op tracers, so nothing is exported even if a library ignores its own
  switch.
- ``HF_HUB_DISABLE_TELEMETRY=1``, ``DO_NOT_TRACK=1``: no usage pings from
  huggingface_hub (and libraries built on it). Model downloads are unaffected.

One more default of the same kind, not about telemetry:

- ``USE_HUB_KERNELS=NO``: since 5.25, transformers loads every model with
  ``use_kernels=True`` unless this is off, and may then download compiled
  kernels from Hugging Face Hub repositories (``kernels-community/*``) and run
  them in the worker, unhashed. Off, models run on the torch code from the
  lock, as before 5.25; the ``kernels`` package stays installed because
  transformers requires it.
"""

from __future__ import annotations

import os

TELEMETRY_OPT_OUTS = {
    "PYANNOTE_METRICS_ENABLED": "false",
    "OTEL_SDK_DISABLED": "true",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "DO_NOT_TRACK": "1",
}

HUB_KERNEL_OPT_OUTS = {
    "USE_HUB_KERNELS": "NO",
}

for _name, _value in {**TELEMETRY_OPT_OUTS, **HUB_KERNEL_OPT_OUTS}.items():
    os.environ.setdefault(_name, _value)
