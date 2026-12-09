"""Export archive details (app/privacy/export.py), pure logic with the in-memory
MinIO fake: the write-only sink zipfile streams into, a transcript that turns
out larger than its row says (its read stops at the first chunk past the
limit), one of exactly the limit, and the operator's contact in the README."""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from datetime import UTC, datetime

import pytest

from app.config import settings
from app.privacy import export
from app.storage import minio_client

pytestmark = pytest.mark.unit

TRANSCRIPTS = settings.minio_bucket_transcripts


def _bundle(*refs: export.ArtifactRef, jobs: list | None = None) -> export.ExportBundle:
    return export.ExportBundle(
        subject_id=uuid.uuid4(),
        email="person@example.com",
        generated_at=datetime(2026, 12, 3, 9, 30, tzinfo=UTC),
        account={},
        jobs=jobs or [],
        audit_events=[],
        account_events=[],
        artifacts=list(refs),
    )


def _archive(bundle: export.ExportBundle) -> zipfile.ZipFile:
    archive = zipfile.ZipFile(io.BytesIO(b"".join(export.iter_zip(bundle))))
    assert archive.testzip() is None
    return archive


def _chunks_read(fake_minio, monkeypatch) -> list[int]:
    """Sizes of the chunks the export takes from the objects it opens."""
    taken: list[int] = []
    real_open = fake_minio.open_object

    def open_object(bucket: str, key: str):
        obj = real_open(bucket, key)
        stream = obj.stream

        def counted(amt: int = 64 * 1024):
            for chunk in stream(amt):
                taken.append(len(chunk))
                yield chunk

        obj.stream = counted
        return obj

    monkeypatch.setattr(minio_client, "open_object", open_object)
    return taken


def test_the_sink_hands_out_what_was_written_once():
    sink = export._ChunkSink()
    assert sink.write(b"PK") == 2
    assert sink.write(memoryview(b"\x03\x04")) == 2  # zipfile also writes views
    sink.flush()
    sink.close()  # a no-op: the archive goes on after zipfile closes its file
    assert sink.take() == b"PK\x03\x04"
    assert sink.take() == b""
    sink.write(b"more")
    assert sink.take() == b"more"


def test_a_transcript_larger_than_its_row_says_is_left_out(fake_minio, monkeypatch):
    monkeypatch.setattr(export, "MAX_ARTIFACT_BYTES", 10)
    key = f"transcripts/{uuid.uuid4()}/{uuid.uuid4()}/result.json"
    stored = b"x" * (4 * 1024**2 + 1)  # many chunks; the row says 3 bytes
    fake_minio.put_object(TRANSCRIPTS, key, stored)
    taken = _chunks_read(fake_minio, monkeypatch)
    entry: dict = {"kind": "json", "bytes": 3, "file": None}
    ref = export.ArtifactRef(path="transcripts/j1/result.json", object_key=key, size=3, entry=entry)

    archive = _archive(_bundle(ref, jobs=[{"id": "j1", "artifacts": [entry]}]))

    assert "transcripts/j1/result.json" not in archive.namelist()
    (job,) = json.loads(archive.read("jobs.json"))
    assert job["artifacts"] == [
        {"kind": "json", "bytes": 3, "file": None, "unavailable": "too_large"}
    ]
    readme = archive.read("README.txt").decode()
    assert "transcripts/j1/result.json: zu groß für den Export" in readme
    assert "transcripts/j1/result.json: too large for the export" in readme
    # The read stopped at the first chunk past the limit, long before the end
    # of the object, and gave its connection back.
    assert len(taken) == 1 and taken[0] < len(stored)
    (opened,) = fake_minio.opened
    assert opened.closed and opened.released


def test_a_transcript_of_exactly_the_limit_goes_into_the_archive(fake_minio, monkeypatch):
    monkeypatch.setattr(export, "MAX_ARTIFACT_BYTES", 10)
    key = f"transcripts/{uuid.uuid4()}/{uuid.uuid4()}/result.txt"
    fake_minio.put_object(TRANSCRIPTS, key, b"0123456789")
    entry: dict = {"kind": "txt", "bytes": 10, "file": None}
    ref = export.ArtifactRef(path="transcripts/j1/result.txt", object_key=key, size=10, entry=entry)

    archive = _archive(_bundle(ref, jobs=[{"id": "j1", "artifacts": [entry]}]))

    assert archive.read("transcripts/j1/result.txt") == b"0123456789"
    (job,) = json.loads(archive.read("jobs.json"))
    assert job["artifacts"] == [{"kind": "txt", "bytes": 10, "file": "transcripts/j1/result.txt"}]
    assert "Fehlende Transkripte" not in archive.read("README.txt").decode()


def test_the_readme_names_the_operators_contact(monkeypatch):
    monkeypatch.setattr(settings, "brand_support_email", "privacy@example.org")
    readme = _archive(_bundle()).read("README.txt").decode()
    assert "Fragen zu diesen Daten: privacy@example.org" in readme
    assert "Questions about this data: privacy@example.org" in readme

    monkeypatch.setattr(settings, "brand_support_email", "")
    readme = _archive(_bundle()).read("README.txt").decode()
    assert "Fragen zu diesen Daten" not in readme and "Questions about" not in readme
