"""Job request validation + filename/header sanitization."""

import pytest
from pydantic import ValidationError

from app.jobs.schemas import JobCreateRequest
from app.storage.minio_client import _safe_disposition_name

pytestmark = pytest.mark.unit


def test_job_defaults():
    j = JobCreateRequest(object_key="uploads/x/y/source.wav", model="tiny")
    assert j.output_formats == ["json", "srt", "vtt", "txt", "tsv"] or "txt" in j.output_formats
    assert j.align is True


def test_job_rejects_unknown_model():
    with pytest.raises(ValidationError):
        JobCreateRequest(object_key="uploads/x/y/s.wav", model="definitely-not-a-model")


def test_job_rejects_bad_format():
    with pytest.raises(ValidationError):
        JobCreateRequest(object_key="uploads/x/y/s.wav", model="tiny", output_formats=["exe"])


def test_disposition_name_strips_injection():
    dirty = 'evil".txt\r\nSet-Cookie: x=y'
    clean = _safe_disposition_name(dirty)
    assert "\r" not in clean and "\n" not in clean and '"' not in clean


def test_disposition_name_fallback():
    assert _safe_disposition_name("") == "transcript"
