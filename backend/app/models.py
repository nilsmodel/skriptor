"""SQLAlchemy ORM models: users, jobs, transcript artifacts, audit events, runtime
settings, retention runs and the erasure journal."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.config import LEGAL_LINK_MAX_LENGTH
from app.db import Base


class IdentityProvider(str, enum.Enum):
    local = "local"
    keycloak = "keycloak"


class AppRole(str, enum.Enum):
    user = "user"
    admin = "admin"


class ApprovalStatus(str, enum.Enum):
    """Whether an admin has let the account in (pilot mode). Accounts that existed
    before pilot mode, and local accounts created by admins, are approved."""

    pending = "pending"
    approved = "approved"
    rejected = "rejected"


class JobStatus(str, enum.Enum):
    pending = "pending"
    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    canceled = "canceled"


class ArtifactKind(str, enum.Enum):
    json = "json"
    srt = "srt"
    vtt = "vtt"
    txt = "txt"
    tsv = "tsv"


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        UniqueConstraint("external_issuer", "external_subject", name="uq_users_external_identity"),
        CheckConstraint(
            "deletion_requested_by IN ('admin', 'self', 'retention', 'restore')",
            name="ck_users_deletion_requested_by",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    # True when `email` itself is confirmed: local accounts (entered by an admin) and
    # SSO accounts whose stored address is the IdP's current verified one. Never for
    # the <subject>@sso.local placeholder. Only a verified address may receive mail.
    email_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    display_name: Mapped[str | None] = mapped_column(String(255))

    # Local accounts only. NULL for OIDC identities.
    password_hash: Mapped[str | None] = mapped_column(Text)

    identity_provider: Mapped[IdentityProvider] = mapped_column(
        Enum(IdentityProvider, name="identity_provider"), nullable=False
    )
    external_issuer: Mapped[str | None] = mapped_column(Text)
    external_subject: Mapped[str | None] = mapped_column(Text)

    app_role: Mapped[AppRole] = mapped_column(
        Enum(AppRole, name="app_role"), nullable=False, default=AppRole.user
    )

    # TOTP (local admins). Secret stored encrypted at rest.
    totp_secret_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # When a not yet confirmed TOTP secret was stored (setup); retention clears it
    # after a day. NULL once confirmed or removed.
    totp_setup_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Last sign-in (local or SSO); basis of the inactive-account period. Rows that
    # existed before the column got the time of migration 0003.
    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Set while the account is being erased: it can neither sign in nor be enabled again.
    deletion_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Who asked for it: admin, self, retention (inactive account) or restore (the
    # erasure journal replayed after a database restore); app/privacy/erasure.py.
    deletion_requested_by: Mapped[str | None] = mapped_column(String(16))
    notify_on_completion: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    approval_status: Mapped[ApprovalStatus] = mapped_column(
        Enum(ApprovalStatus, name="approval_status"),
        nullable=False,
        default=ApprovalStatus.approved,
        server_default=ApprovalStatus.approved.value,
    )

    jobs: Mapped[list[Job]] = relationship(back_populates="user", cascade="all, delete-orphan")


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_jobs_user_idempotency"),
        Index("ix_jobs_user_id", "user_id"),
        Index("ix_jobs_status", "status"),
        Index("ix_jobs_created_at", "created_at"),
        Index("ix_jobs_finished_at", "finished_at"),
        # Retention: media shared by several jobs, objects without a job.
        Index("ix_jobs_input_key", "input_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )

    original_filename: Mapped[str | None] = mapped_column(String(512))
    status: Mapped[JobStatus] = mapped_column(
        Enum(JobStatus, name="job_status"), nullable=False, default=JobStatus.pending
    )
    params: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    input_key: Mapped[str] = mapped_column(Text, nullable=False)
    output_keys: Mapped[dict | None] = mapped_column(JSONB)
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stage: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)
    detected_language: Mapped[str | None] = mapped_column(String(16))

    celery_task_id: Mapped[str | None] = mapped_column(String(255), index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(255))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    # Set by retention once the source media / the transcripts are deleted.
    media_purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    artifacts_purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(back_populates="jobs")
    artifacts: Mapped[list[TranscriptArtifact]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )


class TranscriptArtifact(Base):
    __tablename__ = "transcript_artifacts"
    __table_args__ = (Index("ix_artifacts_job_id", "job_id"),)

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=_uuid)
    job_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[ArtifactKind] = mapped_column(
        Enum(ArtifactKind, name="artifact_kind"), nullable=False
    )
    object_key: Mapped[str] = mapped_column(Text, nullable=False)
    bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    job: Mapped[Job] = relationship(back_populates="artifacts")


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_ts", "ts"),
        Index("ix_audit_actor", "actor_user_id"),
        Index("ix_audit_event_type", "event_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=_uuid)
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True))
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    source_ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(512))
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[dict | None] = mapped_column(JSONB)


# Retention day columns of runtime_settings (app/privacy/policy.py, MAX_DAYS).
_RETENTION_DAY_COLUMNS = (
    "retention_media_max_days",
    "retention_transcript_days",
    "retention_job_days",
    "retention_failed_job_days",
    "retention_audit_days",
    "retention_audit_network_days",
    "retention_inactive_account_days",
)


class RuntimeSettings(Base):
    """Settings admins change at runtime: exactly one row, id = 1 (app/runtime_settings.py).

    The CHECK constraints mirror the policy rules of app/privacy/policy.py, so the
    stored policy is always consistent."""

    __tablename__ = "runtime_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_runtime_settings_singleton"),
        CheckConstraint(
            "retention_mode IN ('off', 'dry_run', 'on')", name="ck_runtime_settings_retention_mode"
        ),
        CheckConstraint(
            " AND ".join(f"{c} BETWEEN 0 AND 3650" for c in _RETENTION_DAY_COLUMNS),
            name="ck_runtime_settings_retention_days_range",
        ),
        CheckConstraint(
            "retention_transcript_days > 0 OR retention_job_days = 0",
            name="ck_runtime_settings_retention_jobs_keep_transcripts",
        ),
        CheckConstraint(
            "retention_job_days = 0 OR retention_job_days >= retention_transcript_days",
            name="ck_runtime_settings_retention_jobs_not_shorter",
        ),
        CheckConstraint(
            "retention_audit_days = 0 OR retention_audit_network_days <= retention_audit_days",
            name="ck_runtime_settings_retention_network_within_audit",
        ),
        CheckConstraint(
            "retention_inactive_account_days = 0 OR retention_inactive_account_days >= 30",
            name="ck_runtime_settings_retention_inactive_minimum",
        ),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)

    # Retention policy (field names of RetentionPolicy with the "retention_" prefix).
    retention_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    retention_media_delete_on_completion: Mapped[bool] = mapped_column(Boolean, nullable=False)
    retention_media_max_days: Mapped[int] = mapped_column(Integer, nullable=False)
    retention_transcript_days: Mapped[int] = mapped_column(Integer, nullable=False)
    retention_job_days: Mapped[int] = mapped_column(Integer, nullable=False)
    retention_failed_job_days: Mapped[int] = mapped_column(Integer, nullable=False)
    retention_audit_days: Mapped[int] = mapped_column(Integer, nullable=False)
    retention_audit_network_days: Mapped[int] = mapped_column(Integer, nullable=False)
    retention_inactive_account_days: Mapped[int] = mapped_column(Integer, nullable=False)
    # Upgrade safety: caps the effective mode at dry_run until an admin activates.
    retention_preview_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # "Run now" request for the maintenance service.
    retention_run_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    pilot_mode: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    # The operator's privacy notice and imprint (decision D15); "" = no link. Checked
    # like PRIVACY_URL / IMPRINT_URL (app/config.py, is_safe_link) before they are
    # stored. The server default lets an older release seed a row without them.
    privacy_url: Mapped[str] = mapped_column(
        String(LEGAL_LINK_MAX_LENGTH), nullable=False, default="", server_default=""
    )
    imprint_url: Mapped[str] = mapped_column(
        String(LEGAL_LINK_MAX_LENGTH), nullable=False, default="", server_default=""
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    # The admin who changed it last (no FK, like audit_events.actor_user_id).
    updated_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True))


class RetentionRun(Base):
    """One retention run. Counts and fixed English error strings only: never object
    keys, e-mail addresses or filenames."""

    __tablename__ = "retention_runs"
    __table_args__ = (
        Index("ix_retention_runs_started_at", "started_at"),
        CheckConstraint(
            "trigger IN ('schedule', 'manual', 'cli')", name="ck_retention_runs_trigger"
        ),
        CheckConstraint("mode IN ('off', 'dry_run', 'on')", name="ck_retention_runs_mode"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=_uuid)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trigger: Mapped[str] = mapped_column(String(16), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    counts: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default="{}")
    errors: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    error_summary: Mapped[str | None] = mapped_column(Text)


class ErasureJournal(Base):
    """An account or a job that was deleted, as its UUID only (app/privacy/journal.py).

    Written in the same transaction as the deletion, mirrored to a file outside
    the database, and replayed after a restore: a dump brings back what was
    deleted after it was taken."""

    __tablename__ = "erasure_journal"
    __table_args__ = (
        UniqueConstraint("kind", "subject_id", name="uq_erasure_journal_subject"),
        CheckConstraint("kind IN ('user', 'job')", name="ck_erasure_journal_kind"),
        Index("ix_erasure_journal_ts", "ts"),
        # The maintenance service appends these to the file.
        Index(
            "ix_erasure_journal_unmirrored",
            "id",
            postgresql_where=text("mirrored_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    subject_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    # When the maintenance service wrote it to the journal file; NULL = not yet.
    mirrored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
