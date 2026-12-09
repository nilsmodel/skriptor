"""JobCreateRequest and UploadRequest: which output formats a job gets, and the bounds
of its options and of an upload's filename, from both sides."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.jobs.schemas import VALID_FORMATS, JobCreateRequest, UploadRequest

pytestmark = pytest.mark.unit

KEY = "uploads/u/p/source.wav"


def test_requested_formats_are_kept_as_given():
    job = JobCreateRequest(object_key=KEY, model="tiny", output_formats=["srt", "txt"])
    assert job.output_formats == ["srt", "txt"]


def test_an_empty_format_list_means_every_format():
    job = JobCreateRequest(object_key=KEY, model="tiny", output_formats=[])
    assert job.output_formats == list(VALID_FORMATS)


def test_the_format_error_names_the_allowed_formats_not_the_submitted_ones():
    with pytest.raises(ValidationError) as exc:
        JobCreateRequest(object_key=KEY, model="tiny", output_formats=["srt", "<script>"])
    message = exc.value.errors()[0]["msg"]
    assert "<script>" not in message
    assert all(f in message for f in VALID_FORMATS)


def test_the_model_defaults_to_the_configured_one():
    from app.config import settings

    assert JobCreateRequest(object_key=KEY).model == settings.whisperx_default_model


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("min_speakers", 1),
        ("min_speakers", 50),
        ("max_speakers", 1),
        ("max_speakers", 50),
        ("batch_size", 1),
        ("batch_size", 64),
        ("language", "x" * 16),
        ("object_key", "k"),
        ("object_key", "k" * 1024),
        ("original_filename", "x" * 512),
    ],
)
def test_options_at_their_bounds_are_accepted(field, value):
    job = JobCreateRequest(**{"object_key": KEY, "model": "tiny", field: value})
    assert getattr(job, field) == value


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("min_speakers", 0),
        ("min_speakers", 51),
        ("max_speakers", 0),
        ("max_speakers", 51),
        ("batch_size", 0),
        ("batch_size", 65),
        ("language", "x" * 17),
        ("object_key", ""),
        ("object_key", "k" * 1025),
        ("original_filename", "x" * 513),
    ],
)
def test_options_out_of_bounds_are_rejected(field, value):
    with pytest.raises(ValidationError) as exc:
        JobCreateRequest(**{"object_key": KEY, "model": "tiny", field: value})
    assert [e["loc"] for e in exc.value.errors()] == [(field,)]


@pytest.mark.parametrize("filename", ["a", "x" * 512])
def test_upload_filenames_of_1_to_512_characters_are_accepted(filename):
    assert UploadRequest(filename=filename).filename == filename


@pytest.mark.parametrize("filename", ["", "x" * 513])
def test_an_empty_or_overlong_upload_filename_is_rejected(filename):
    with pytest.raises(ValidationError) as exc:
        UploadRequest(filename=filename)
    assert [e["loc"] for e in exc.value.errors()] == [("filename",)]
