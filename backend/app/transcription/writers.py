"""Render WhisperX results into subtitle/text/json formats and upload to MinIO."""

from __future__ import annotations

import os
import tempfile

from app.config import settings
from app.logging_config import get_logger
from app.storage import minio_client

log = get_logger("worker.writers")

_CONTENT_TYPES = {
    "json": "application/json",
    "srt": "application/x-subrip",
    "vtt": "text/vtt",
    "txt": "text/plain",
    "tsv": "text/tab-separated-values",
}

_WRITER_OPTIONS = {
    "highlight_words": False,
    "max_line_count": None,
    "max_line_width": None,
    "max_words_per_line": None,
}


def _fmt_ts(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def render_pretty_txt(result: dict) -> str:
    """Readable transcript: one line per segment with timestamp and (if diarized)
    speaker label — so a single .txt is already nicely structured."""
    lines: list[str] = []
    for seg in result.get("segments", []):
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        ts = _fmt_ts(seg.get("start", 0) or 0)
        speaker = seg.get("speaker")
        prefix = f"[{ts}] " + (f"{speaker}: " if speaker else "")
        lines.append(prefix + text)
    return "\n".join(lines) + ("\n" if lines else "")


def write_and_upload(
    result: dict,
    audio_path: str,
    *,
    user_id: str,
    job_id: str,
    formats: list[str],
) -> list[tuple[str, str, int]]:
    """Return list of (kind, object_key, bytes) for each produced artifact."""
    from whisperx.utils import get_writer

    produced: list[tuple[str, str, int]] = []
    stem = os.path.splitext(os.path.basename(audio_path))[0]

    with tempfile.TemporaryDirectory() as outdir:
        for fmt in formats:
            if fmt == "txt":
                # Our own speaker/timestamp-annotated transcript.
                data = render_pretty_txt(result).encode("utf-8")
            else:
                writer = get_writer(fmt, outdir)
                try:
                    writer(result, audio_path, _WRITER_OPTIONS)
                except TypeError:
                    writer(result, audio_path, **_WRITER_OPTIONS)
                fpath = os.path.join(outdir, f"{stem}.{fmt}")
                if not os.path.exists(fpath):
                    log.warning("writer_no_output", fmt=fmt, expected=fpath)
                    continue
                with open(fpath, "rb") as fh:
                    data = fh.read()

            key = f"transcripts/{user_id}/{job_id}/result.{fmt}"
            minio_client.put_bytes(
                settings.minio_bucket_transcripts,
                key,
                data,
                content_type=_CONTENT_TYPES.get(fmt, "application/octet-stream"),
            )
            produced.append((fmt, key, len(data)))
            log.info("artifact_written", fmt=fmt, bytes=len(data))

    return produced
