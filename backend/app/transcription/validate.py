"""Input validation: never trust the client's extension or MIME type.

Uses ffprobe to confirm the upload actually contains a decodable audio stream and
respects the configured duration cap, before any expensive model work.
"""

from __future__ import annotations

import json
import math
import subprocess

from app.config import settings


class InvalidAudio(Exception):
    pass


def probe_duration(path: str) -> float:
    """Return audio duration in seconds; raise InvalidAudio if not valid audio."""
    try:
        out = subprocess.run(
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

    # Fail closed: ffprobe omits an unknown duration from its JSON entirely, and a
    # missing, zero, NaN or unparseable value must not slip past the cap as 0.0.
    try:
        duration = float(meta.get("format", {}).get("duration"))
    except (TypeError, ValueError):
        duration = math.nan
    if not (math.isfinite(duration) and duration > 0):
        raise InvalidAudio(
            "Audiodauer konnte nicht ermittelt werden (fehlende oder ungültige Metadaten)."
        )

    if duration > settings.max_audio_seconds:
        raise InvalidAudio(f"Audio ist zu lang ({int(duration)}s > {settings.max_audio_seconds}s).")
    return duration
