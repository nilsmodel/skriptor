"""Warm, in-process WhisperX model cache (worker only).

Models are loaded lazily and kept resident for the lifetime of the worker child
(concurrency=1, max-tasks-per-child=0), so the expensive load happens at most once
per model size / alignment language.
"""

from __future__ import annotations

import threading

from app.config import settings
from app.logging_config import get_logger

log = get_logger("worker.models")

_lock = threading.Lock()
_asr: dict[str, object] = {}
_align: dict[str, tuple] = {}
_diarizer: object | None = None


def _device() -> str:
    return settings.whisperx_device


def _compute_type() -> str:
    return settings.whisperx_compute_type


def get_asr_model(size: str):
    import whisperx

    with _lock:
        if size not in _asr:
            log.info("loading_asr_model", size=size, device=_device(), compute=_compute_type())
            _asr[size] = whisperx.load_model(
                size,
                _device(),
                compute_type=_compute_type(),
                download_root=settings.whisperx_model_cache_dir,
            )
        return _asr[size]


def get_align_model(language: str):
    """Return (model, metadata) for a language, or raise if unsupported."""
    import whisperx

    with _lock:
        if language not in _align:
            log.info("loading_align_model", language=language)
            model_a, metadata = whisperx.load_align_model(language_code=language, device=_device())
            _align[language] = (model_a, metadata)
        return _align[language]


def get_diarizer():
    from whisperx.diarize import DiarizationPipeline

    global _diarizer
    with _lock:
        if _diarizer is None:
            token = settings.hf_token or None
            if not token:
                raise RuntimeError(
                    "Speaker-Diarization benötigt einen HuggingFace-Token "
                    "(HF_TOKEN in .env oder secrets/hf_token)."
                )
            model_name = settings.whisperx_diarization_model or None  # None => whisperx default
            log.info("loading_diarizer", model=model_name or "default(community-1)")
            try:
                _diarizer = DiarizationPipeline(
                    model_name=model_name, use_auth_token=token, device=_device()
                )
            except TypeError:
                # Newer whisperx renamed the argument to `token`.
                _diarizer = DiarizationPipeline(
                    model_name=model_name, token=token, device=_device()
                )
        return _diarizer


def warm_default() -> None:
    """Preload the default ASR model at worker start (GPU only).

    On CPU we skip preloading: loading a large model (e.g. large-v3) at init would
    block the worker from consuming jobs for a long time. CPU workers load the
    requested model lazily on first use instead.
    """
    if _device() != "cuda":
        log.info("warm_default_skipped", reason="cpu", device=_device())
        return
    try:
        get_asr_model(settings.whisperx_default_model)
    except Exception as exc:  # noqa: BLE001
        log.warning("warm_default_failed", error=str(exc))


def release_transient_memory() -> None:
    """Free GPU/CPU scratch memory between jobs (models stay resident)."""
    import gc

    gc.collect()
    if _device() == "cuda":
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception as exc:  # noqa: BLE001 — best effort: the job's result stands
            # Often the first sign of a broken CUDA context, which fails later jobs too.
            log.warning("cuda_empty_cache_failed", error=str(exc))
