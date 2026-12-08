"""Input validation: never trust the client's extension or MIME type.

Uses ffprobe to confirm the upload actually contains a decodable audio stream and
respects the configured duration cap, before any expensive model work.
"""

from __future__ import annotations

import json
import math
import os
import subprocess  # nosec B404  # ffprobe only, with a fixed argv list and no shell

from app.config import settings
from app.logging_config import get_logger

log = get_logger("worker.validate")


class InvalidAudio(Exception):
    pass


def probe_duration(path: str) -> float:
    """Return audio duration in seconds (0.0 = unknown); raise InvalidAudio if not valid audio."""
    try:
        out = subprocess.run(  # nosec B603 B607  # fixed argv list, no shell; ffprobe from the image's PATH, the path is the worker's own mkstemp file
            [
                "ffprobe",
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_streams",
                "-show_format",
                path,
            ],
            capture_output=True,
            timeout=120,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        raise InvalidAudio(
            "Datei konnte nicht analysiert werden (kein gültiges Medienformat)."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise InvalidAudio("Analyse der Datei hat das Zeitlimit überschritten.") from exc

    try:
        meta = json.loads(out.stdout)
    except json.JSONDecodeError as exc:
        raise InvalidAudio("Analyseergebnis unlesbar.") from exc

    streams = meta.get("streams", [])
    if not any(s.get("codec_type") == "audio" for s in streams):
        raise InvalidAudio("Datei enthält keine Audiospur.")

    # Unknown duration (ffprobe omits it, e.g. for streamed WebM from browser
    # recorders): accept it - pipeline._decode_pcm16 enforces the cap on what is
    # actually decoded, so missing or bogus metadata cannot bypass the limit.
    try:
        duration = float(meta.get("format", {}).get("duration"))
    except (TypeError, ValueError):
        duration = math.nan
    if not (math.isfinite(duration) and duration > 0):
        log.info("duration_unknown_decode_capped", path=os.path.basename(path))
        return 0.0

    if duration > settings.max_audio_seconds:
        raise InvalidAudio(f"Audio ist zu lang ({int(duration)}s > {settings.max_audio_seconds}s).")
    return duration
