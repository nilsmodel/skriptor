"""The four-stage WhisperX pipeline: ASR -> alignment -> (diarization) -> result.

Progress and cooperative cancellation are reported via callbacks between stages,
so a cancel is honored promptly without tearing down the warm model.
"""

from __future__ import annotations

from collections.abc import Callable

from app.config import settings
from app.logging_config import get_logger
from app.transcription import model_cache

log = get_logger("worker.pipeline")


class Cancelled(Exception):
    pass


ProgressCb = Callable[[int, str], None]
CancelCb = Callable[[], bool]


def run(
    audio_path: str, params: dict, *, progress: ProgressCb, cancel: CancelCb
) -> tuple[dict, str]:
    import whisperx

    device = settings.whisperx_device

    def _check_cancel() -> None:
        if cancel():
            raise Cancelled()

    _check_cancel()
    audio = whisperx.load_audio(audio_path)

    # ---- 1) ASR ----------------------------------------------------------
    progress(20, "transcribe")
    model = model_cache.get_asr_model(params.get("model", settings.whisperx_default_model))
    language = params.get("language") or None
    batch_size = int(params.get("batch_size") or settings.whisperx_batch_size)
    result = model.transcribe(audio, batch_size=batch_size, language=language)
    detected = result.get("language") or language or "unknown"
    log.info("asr_done", language=detected, segments=len(result.get("segments", [])))
    _check_cancel()

    # ---- 2) Forced alignment (word-level timestamps) --------------------
    if params.get("align", True):
        progress(55, "align")
        try:
            model_a, metadata = model_cache.get_align_model(detected)
            aligned = whisperx.align(
                result["segments"],
                model_a,
                metadata,
                audio,
                device,
                return_char_alignments=False,
            )
            result["segments"] = aligned["segments"]
            if "word_segments" in aligned:
                result["word_segments"] = aligned["word_segments"]
            log.info("align_done", language=detected)
        except Exception as exc:  # noqa: BLE001 — unsupported language etc.
            log.warning("align_skipped", language=detected, error=str(exc))
    _check_cancel()

    # ---- 3) Speaker diarization (optional) ------------------------------
    if params.get("diarize"):
        progress(75, "diarize")
        diarizer = model_cache.get_diarizer()
        kwargs: dict = {}
        if params.get("min_speakers"):
            kwargs["min_speakers"] = int(params["min_speakers"])
        if params.get("max_speakers"):
            kwargs["max_speakers"] = int(params["max_speakers"])
        diarize_segments = diarizer(audio, **kwargs)
        result = whisperx.assign_word_speakers(diarize_segments, result)
        log.info("diarize_done")
    _check_cancel()

    # Re-attach the detected language (align() drops it) before writing outputs.
    result["language"] = detected
    progress(82, "write")
    return result, detected
