"""Pydantic models for upload + job endpoints."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.config import settings
from app.models import JobStatus

VALID_FORMATS = ("json", "srt", "vtt", "txt", "tsv")


class UploadRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=512)


class UploadResponse(BaseModel):
    upload_url: str
    object_key: str
    method: str = "PUT"
    expires_in: int
    proxy: bool = False  # True => PUT goes to the API (needs cookie + CSRF), not MinIO


class JobCreateRequest(BaseModel):
    object_key: str = Field(min_length=1, max_length=1024)
    original_filename: str | None = Field(default=None, max_length=512)
    model: str = Field(default_factory=lambda: settings.whisperx_default_model)
    language: str | None = Field(default=None, max_length=16)  # None => auto-detect
    diarize: bool = False
    min_speakers: int | None = Field(default=None, ge=1, le=50)
    max_speakers: int | None = Field(default=None, ge=1, le=50)
    align: bool = True
    output_formats: list[str] = Field(default_factory=lambda: list(VALID_FORMATS))
    batch_size: int | None = Field(default=None, ge=1, le=64)

    @field_validator("model")
    @classmethod
    def _model_allowed(cls, v: str) -> str:
        if v not in settings.allowed_models_list:
            raise ValueError(f"Modell nicht erlaubt. Erlaubt: {settings.allowed_models_list}")
        return v

    @field_validator("output_formats")
    @classmethod
    def _formats_valid(cls, v: list[str]) -> list[str]:
        # The message names the allowed formats, never the submitted ones (it is
        # returned in the 422 response).
        if any(f not in VALID_FORMATS for f in v):
            raise ValueError(f"Ungültige Formate. Erlaubt: {list(VALID_FORMATS)}")
        return v or list(VALID_FORMATS)


class ArtifactInfo(BaseModel):
    kind: str
    bytes: int


class JobResponse(BaseModel):
    id: str
    status: JobStatus
    progress: int
    stage: str | None
    original_filename: str | None
    detected_language: str | None
    params: dict
    error: str | None
    artifacts: list[ArtifactInfo] = []
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    # Retention (app/privacy/policy.py). Set once retention deleted the source
    # media / the results (transcripts, and with them the filename):
    media_purged_at: datetime | None = None
    artifacts_purged_at: datetime | None = None
    # When the results / the whole entry will be deleted: lower bounds (the first
    # retention run after them deletes), computed from the periods that apply now.
    # Null while nothing is scheduled (retention not active, period 0, job unfinished).
    artifacts_expire_at: datetime | None = None
    expires_at: datetime | None = None


class JobListResponse(BaseModel):
    jobs: list[JobResponse]
    total: int


class DownloadResponse(BaseModel):
    url: str
    expires_in: int


class Capabilities(BaseModel):
    models: list[str]
    default_model: str
    formats: list[str]
    diarization_available: bool
    max_upload_bytes: int
    max_audio_seconds: int
    # Common container/codec extensions ffmpeg can decode (audio track required).
    accepted_media: list[str]
    storage_proxy: bool = False
