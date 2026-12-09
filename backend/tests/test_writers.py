"""Transcript artifacts: Skriptor's own annotated .txt, WhisperX's writers for the
other formats, one upload per format to the transcripts bucket, nothing left in the
worker's scratch directory."""

from __future__ import annotations

import os
import sys
import types

import pytest

from app.config import settings
from app.transcription import writers

pytestmark = pytest.mark.unit

TRANSCRIPTS = settings.minio_bucket_transcripts
_OPTIONS = {
    "highlight_words": False,
    "max_line_count": None,
    "max_line_width": None,
    "max_words_per_line": None,
}


class _LogRecorder:
    """Stands in for a module's structlog logger and records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def __getattr__(self, level: str):
        return lambda event, **kw: self.calls.append((level, event, kw))


class _FakeWhisperxUtils:
    """``whisperx.utils`` stand-in: ``get_writer(fmt, outdir)`` returns a writer that,
    like WhisperX's, writes ``<outdir>/<stem of the audio>.<fmt>``.

    ``keyword_only``: formats whose writer takes the options as keyword arguments
    (other WhisperX versions); ``silent``: formats whose writer writes nothing."""

    def __init__(self, *, keyword_only=(), silent=()) -> None:
        self.keyword_only = set(keyword_only)
        self.silent = set(silent)
        self.calls: list[dict] = []  # one entry per writer invocation that got through

    def get_writer(self, fmt: str, outdir: str):
        def _write(result: dict, audio_path: str, options: dict) -> None:
            self.calls.append(
                {"fmt": fmt, "outdir": outdir, "audio_path": audio_path, "options": options}
            )
            if fmt in self.silent:
                return
            stem = os.path.splitext(os.path.basename(audio_path))[0]
            with open(os.path.join(outdir, f"{stem}.{fmt}"), "w", encoding="utf-8") as fh:
                fh.write(f"{fmt}|{result['segments'][0]['text']}")

        def positional(result, audio_path, options):
            _write(result, audio_path, options)

        def keywords(
            result,
            audio_path,
            *,
            highlight_words,
            max_line_count,
            max_line_width,
            max_words_per_line,
        ):
            options = {
                "highlight_words": highlight_words,
                "max_line_count": max_line_count,
                "max_line_width": max_line_width,
                "max_words_per_line": max_words_per_line,
            }
            _write(result, audio_path, options)

        return keywords if fmt in self.keyword_only else positional


@pytest.fixture
def whisperx_utils(monkeypatch):
    def _install(**kw) -> _FakeWhisperxUtils:
        fake = _FakeWhisperxUtils(**kw)
        pkg = types.ModuleType("whisperx")
        utils = types.ModuleType("whisperx.utils")
        utils.get_writer = fake.get_writer
        pkg.utils = utils
        monkeypatch.setitem(sys.modules, "whisperx", pkg)
        monkeypatch.setitem(sys.modules, "whisperx.utils", utils)
        return fake

    return _install


@pytest.fixture
def uploads(monkeypatch) -> list[tuple[str, str, bytes, str]]:
    """Record ``put_bytes`` (bucket, key, data, content type); the real one needs MinIO."""
    stored: list[tuple[str, str, bytes, str]] = []

    def _put(bucket, key, data, content_type="application/octet-stream"):
        stored.append((bucket, key, data, content_type))
        return len(data)

    monkeypatch.setattr(writers.minio_client, "put_bytes", _put)
    return stored


# The worker's copy of the recording (tasks._run: mkstemp in TMPDIR); never opened here.
_AUDIO = os.path.join("worker-tmp", "tmpk3j2.m4a")
_RESULT = {
    "language": "de",
    "segments": [
        {"start": 0.4, "end": 2.0, "text": " Grüße aus Köln ", "speaker": "SPEAKER_00"},
        {"start": 65.2, "end": 67.0, "text": "Wie geht's?"},
    ],
}


def _write(formats):
    return writers.write_and_upload(
        _RESULT, _AUDIO, user_id="user-1", job_id="job-1", formats=formats
    )


# ---- the annotated plain-text transcript --------------------------------------------
@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, "00:00"),
        (59.9, "00:59"),  # truncated, never rounded up
        (61, "01:01"),
        (3599, "59:59"),
        (3600, "1:00:00"),
        (3725.5, "1:02:05"),
        (36000, "10:00:00"),
        (-3, "00:00"),
    ],
)
def test_timestamps_show_hours_only_when_needed(seconds, expected):
    assert writers._fmt_ts(seconds) == expected


def test_pretty_txt_has_one_line_per_spoken_segment():
    result = {
        "segments": [
            {"start": 0.4, "text": " Hallo zusammen ", "speaker": "SPEAKER_00"},
            {"start": 65.2, "text": "Wie geht's?"},  # not diarized: no speaker label
            {"start": 70.0, "text": "   "},  # silence: no line
            {"start": 71.0, "text": None},
            {"start": 3725.0, "text": "Ende", "speaker": ""},
            {"start": None, "text": "ohne Zeit"},  # no start: shown at 00:00
            {"text": "ohne Start", "speaker": "SPEAKER_01"},
        ]
    }
    assert writers.render_pretty_txt(result) == (
        "[00:00] SPEAKER_00: Hallo zusammen\n"
        "[01:05] Wie geht's?\n"
        "[1:02:05] Ende\n"
        "[00:00] ohne Zeit\n"
        "[00:00] SPEAKER_01: ohne Start\n"
    )


@pytest.mark.parametrize(
    "result", [{}, {"segments": []}, {"segments": [{"start": 1.0, "text": "  "}]}]
)
def test_pretty_txt_without_speech_is_empty(result):
    assert writers.render_pretty_txt(result) == ""


# ---- write_and_upload ----------------------------------------------------------------
def test_txt_is_rendered_by_skriptor_not_by_a_whisperx_writer(whisperx_utils, uploads):
    fake = whisperx_utils()
    produced = _write(["txt"])

    data = "[00:00] SPEAKER_00: Grüße aus Köln\n[01:05] Wie geht's?\n".encode()
    key = "transcripts/user-1/job-1/result.txt"
    assert uploads == [(TRANSCRIPTS, key, data, "text/plain")]
    assert produced == [("txt", key, len(data))]  # bytes, not characters (UTF-8 umlauts)
    assert fake.calls == []


def test_other_formats_come_from_whisperx_writers_with_their_content_types(whisperx_utils, uploads):
    fake = whisperx_utils()
    produced = _write(["json", "srt", "vtt", "tsv"])

    expected_types = {
        "json": "application/json",
        "srt": "application/x-subrip",
        "vtt": "text/vtt",
        "tsv": "text/tab-separated-values",
    }
    assert [(b, k, ct) for b, k, _, ct in uploads] == [
        (TRANSCRIPTS, f"transcripts/user-1/job-1/result.{fmt}", ct)
        for fmt, ct in expected_types.items()
    ]
    # The uploaded bytes are exactly what each writer put into <stem>.<fmt>.
    for (_, _, data, _), fmt in zip(uploads, expected_types, strict=True):
        assert data == f"{fmt}| Grüße aus Köln ".encode()
    assert produced == [
        (fmt, key, len(data))
        for fmt, (_, key, data, _) in zip(expected_types, uploads, strict=True)
    ]
    assert [c["fmt"] for c in fake.calls] == list(expected_types)
    assert all(c["audio_path"] == _AUDIO for c in fake.calls)
    assert all(c["options"] == _OPTIONS for c in fake.calls)


def test_writer_that_wants_keyword_options_gets_them(whisperx_utils, uploads):
    fake = whisperx_utils(keyword_only={"srt"})
    produced = _write(["srt"])

    assert [c["options"] for c in fake.calls] == [_OPTIONS]
    assert uploads[0][1:] == (
        "transcripts/user-1/job-1/result.srt",
        "srt| Grüße aus Köln ".encode(),
        "application/x-subrip",
    )
    assert [kind for kind, _, _ in produced] == ["srt"]


def test_format_whose_writer_wrote_nothing_is_skipped_and_logged(
    whisperx_utils, uploads, monkeypatch
):
    whisperx_utils(silent={"vtt"})
    log = _LogRecorder()
    monkeypatch.setattr(writers, "log", log)

    produced = _write(["vtt", "json"])

    assert [kind for kind, _, _ in produced] == ["json"]
    assert [key for _, key, _, _ in uploads] == ["transcripts/user-1/job-1/result.json"]
    warnings = [(event, kw) for level, event, kw in log.calls if level == "warning"]
    assert len(warnings) == 1
    event, kw = warnings[0]
    assert event == "writer_no_output" and kw["fmt"] == "vtt"
    assert kw["expected"].endswith(os.sep + "tmpk3j2.vtt")


def test_format_without_a_known_content_type_is_uploaded_as_binary(whisperx_utils, uploads):
    whisperx_utils()
    _write(["aud"])
    assert uploads[0][1] == "transcripts/user-1/job-1/result.aud"
    assert uploads[0][3] == "application/octet-stream"


def test_each_artifact_is_logged_with_its_size(whisperx_utils, uploads, monkeypatch):
    whisperx_utils()
    log = _LogRecorder()
    monkeypatch.setattr(writers, "log", log)
    produced = _write(["txt", "json"])
    assert [(level, event, kw) for level, event, kw in log.calls] == [
        ("info", "artifact_written", {"fmt": fmt, "bytes": size}) for fmt, _, size in produced
    ]


def test_scratch_directory_is_gone_after_the_upload(whisperx_utils, uploads):
    fake = whisperx_utils()
    _write(["json", "srt"])
    outdirs = {c["outdir"] for c in fake.calls}
    assert len(outdirs) == 1  # one scratch directory per job
    assert not os.path.exists(outdirs.pop())


def test_scratch_directory_is_gone_when_the_upload_fails(whisperx_utils, monkeypatch):
    fake = whisperx_utils()

    def _down(*_a, **_k):
        raise ConnectionError("storage unreachable")

    monkeypatch.setattr(writers.minio_client, "put_bytes", _down)
    with pytest.raises(ConnectionError):
        _write(["json"])
    assert not os.path.exists(fake.calls[0]["outdir"])
