"""The four-stage WhisperX pipeline: ASR -> alignment -> (diarization) -> result.

Progress and cooperative cancellation are reported via callbacks between stages,
so a cancel is honored promptly without tearing down the warm model.
"""

from __future__ import annotations

import subprocess  # nosec B404  # ffmpeg only, with a fixed argv list and no shell
from collections.abc import Callable

from app.config import settings
from app.logging_config import get_logger
from app.transcription import model_cache
from app.transcription.validate import InvalidAudio

log = get_logger("worker.pipeline")

# == whisperx.audio.SAMPLE_RATE (3.8.6); duplicated so this module stays importable
# without whisperx/torch (tests).
_SAMPLE_RATE = 16000
_PCM_BYTES_PER_SECOND = _SAMPLE_RATE * 2  # mono s16le


class Cancelled(Exception):
    pass


ProgressCb = Callable[[int, str], None]
CancelCb = Callable[[], bool]


def _decode_pcm16(path: str) -> bytes:
    """Decode like whisperx.audio.load_audio (3.8.6, same ffmpeg argv), but bounded.

    validate.py only sees container metadata, which can lie or be missing; this caps
    what is actually decoded into RAM. -t stops after the cap (+1 s rounding slack),
    -fs is a byte backstop that does not depend on timestamps, and the timeout ends
    a hung ffmpeg. Reaching the cut means the audio is longer than allowed.

    ``-hide_banner -loglevel error``: on a failure the worker logs ffmpeg's
    stderr, which would otherwise list the recording's metadata (title, artist,
    comments, the location a phone recorded, the device).
    """
    limit_s = settings.max_audio_seconds + 1
    max_bytes = limit_s * _PCM_BYTES_PER_SECOND
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-threads",
        "0",
        "-i",
        path,
        "-t",
        str(limit_s),
        "-fs",
        str(max_bytes + _PCM_BYTES_PER_SECOND),
        "-f",
        "s16le",
        "-ac",
        "1",
        "-acodec",
        "pcm_s16le",
        "-ar",
        str(_SAMPLE_RATE),
        "-",
    ]
    try:
        # Generous: ffmpeg decodes far faster than real time; this only bounds a hang.
        timeout = 600 + settings.max_audio_seconds // 10
        out = subprocess.run(cmd, capture_output=True, check=True, timeout=timeout).stdout  # nosec B603  # fixed argv list, no shell; the path is the worker's own mkstemp file
    except subprocess.CalledProcessError as exc:
        log.warning("decode_failed", stderr=(exc.stderr or b"").decode(errors="replace")[-2000:])
        raise InvalidAudio("Audio konnte nicht dekodiert werden.") from exc
    except subprocess.TimeoutExpired as exc:
        raise InvalidAudio("Dekodieren der Datei hat das Zeitlimit überschritten.") from exc
    if len(out) >= max_bytes:
        raise InvalidAudio(f"Audio ist zu lang (> {settings.max_audio_seconds}s).")
    return out


def _load_audio_bounded(path: str):
    """16 kHz mono float32 waveform, identical to whisperx.audio.load_audio's."""
    import numpy as np

    out = _decode_pcm16(path)
    return np.frombuffer(out, np.int16).flatten().astype(np.float32) / 32768.0


def run(
    audio_path: str, params: dict, *, progress: ProgressCb, cancel: CancelCb
) -> tuple[dict, str]:
    import whisperx

    device = settings.whisperx_device

    def _check_cancel() -> None:
        if cancel():
            raise Cancelled()

    _check_cancel()
    audio = _load_audio_bounded(audio_path)

    # ---- 1) ASR ----------------------------------------------------------
    progress(20, "transcribe")
    model = model_cache.get_asr_model(params.get("model", settings.whisperx_default_model))
    language = params.get("language") or None
    # No batch_size in the job (the web UI never sends one) => this worker's setting.
    batch_size = int(params.get("batch_size") or settings.whisperx_batch_size)
    result = model.transcribe(audio, batch_size=batch_size, language=language)
    detected = result.get("language") or language or "unknown"
    log.info(
        "asr_done",
        language=detected,
        segments=len(result.get("segments", [])),
        batch_size=batch_size,
    )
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
