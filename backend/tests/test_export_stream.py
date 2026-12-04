"""The export archive is streamed (app/privacy/export.py): pure logic, no Docker."""

from __future__ import annotations

import io
import uuid
import zipfile
from datetime import UTC, datetime

import pytest

from app.privacy import export

pytestmark = pytest.mark.unit


def test_zip_is_streamed_in_pieces(monkeypatch):
    """Each transcript leaves the server before the next one is read."""
    reads: list[str] = []

    def fake_read(key: str) -> bytes:
        reads.append(key)
        return key.encode() * 100

    monkeypatch.setattr(export, "_read_object", fake_read)
    refs = [
        export.ArtifactRef(
            path=f"transcripts/j{i}/result.txt", object_key=f"k{i}", size=10, entry={}
        )
        for i in range(3)
    ]
    bundle = export.ExportBundle(
        subject_id=uuid.uuid4(),
        email="person@example.com",
        generated_at=datetime(2026, 12, 3, tzinfo=UTC),
        account={},
        jobs=[],
        audit_events=[],
        account_events=[],
        artifacts=refs,
    )
    stream = export.iter_zip(bundle)
    first = next(stream)
    assert first and reads == ["k0"]
    rest = b"".join(stream)
    archive = zipfile.ZipFile(io.BytesIO(first + rest))
    assert archive.testzip() is None
    assert archive.read("transcripts/j2/result.txt") == b"k2" * 100
    assert [r.entry["file"] for r in refs] == [r.path for r in refs]
    assert export.filename(bundle).endswith("-20261203.zip")


def test_a_client_leaving_mid_way_ends_the_stream_cleanly(monkeypatch):
    monkeypatch.setattr(export, "_read_object", lambda key: b"x" * 1000)
    refs = [
        export.ArtifactRef(
            path=f"transcripts/j{i}/result.txt", object_key=f"k{i}", size=1, entry={}
        )
        for i in range(3)
    ]
    bundle = export.ExportBundle(
        subject_id=uuid.uuid4(),
        email="person@example.com",
        generated_at=datetime(2026, 12, 3, tzinfo=UTC),
        account={},
        jobs=[],
        audit_events=[],
        account_events=[],
        artifacts=refs,
    )
    stream = export.iter_zip(bundle)
    next(stream)
    stream.close()  # what Starlette does when the client disconnects: no error
