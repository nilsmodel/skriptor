"""runtime settings, retention bookkeeping, user activity and approval status

Data model for the retention policy and the pilot mode. Additive: it deletes
nothing and changes no existing value.

- ``runtime_settings``: one row (id = 1) with the retention policy, the upgrade
  preview flag and the pilot-mode switch, seeded from the environment
  (``RETENTION_*``, ``PILOT_MODE``). CHECK constraints mirror the policy rules
  of app/privacy/policy.py.
- ``retention_runs``: the history of retention runs (counts only).
- ``users``: ``last_activity_at`` (existing rows get the time of this migration,
  so no account counts as inactive right after the upgrade),
  ``deletion_requested_at``, ``notify_on_completion`` (true) and
  ``approval_status`` (existing rows: approved).
- ``jobs``: ``media_purged_at``, ``artifacts_purged_at``, index on ``finished_at``.

Upgrade safety: when accounts already exist, the row is seeded with mode
dry_run at most and ``retention_preview_required``. The app then deletes
nothing time-based until an admin activates retention, also when the
environment says RETENTION_MODE=on with RETENTION_LOCKED=true. A fresh
installation (no accounts yet) takes the environment's mode as it is; an unset
RETENTION_MODE means dry_run there as well.

The seed reads the environment through the app settings (as revision 0002
does), with the defaults of this revision frozen here.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DAY_COLUMNS = (
    "retention_media_max_days",
    "retention_transcript_days",
    "retention_job_days",
    "retention_failed_job_days",
    "retention_audit_days",
    "retention_audit_network_days",
    "retention_inactive_account_days",
)
# Environment defaults as of this revision (app/config.py).
_SEED_DEFAULTS: dict[str, object] = {
    "retention_media_delete_on_completion": True,
    "retention_media_max_days": 3,
    "retention_transcript_days": 30,
    "retention_job_days": 30,
    "retention_failed_job_days": 7,
    "retention_audit_days": 90,
    "retention_audit_network_days": 30,
    "retention_inactive_account_days": 0,
}
_MODES = ("off", "dry_run", "on")

_approval_status = postgresql.ENUM(
    "pending", "approved", "rejected", name="approval_status", create_type=False
)


def _env_seed() -> tuple[str, dict[str, object], bool]:
    """(environment mode, policy column values, pilot mode) from the app settings."""
    from app.config import settings  # only when the revision runs, not on `alembic history`

    mode = getattr(settings, "retention_mode", None) or "dry_run"
    values = {name: getattr(settings, name, default) for name, default in _SEED_DEFAULTS.items()}
    return mode, values, bool(getattr(settings, "pilot_mode", False))


def upgrade() -> None:
    op.create_table(
        "runtime_settings",
        sa.Column("id", sa.SmallInteger(), primary_key=True, autoincrement=False),
        sa.Column("retention_mode", sa.String(16), nullable=False),
        sa.Column("retention_media_delete_on_completion", sa.Boolean(), nullable=False),
        *(sa.Column(name, sa.Integer(), nullable=False) for name in _DAY_COLUMNS),
        sa.Column(
            "retention_preview_required", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("retention_run_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pilot_mode", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint("id = 1", name="ck_runtime_settings_singleton"),
        sa.CheckConstraint(
            "retention_mode IN ('off', 'dry_run', 'on')", name="ck_runtime_settings_retention_mode"
        ),
        sa.CheckConstraint(
            " AND ".join(f"{c} BETWEEN 0 AND 3650" for c in _DAY_COLUMNS),
            name="ck_runtime_settings_retention_days_range",
        ),
        sa.CheckConstraint(
            "retention_transcript_days > 0 OR retention_job_days = 0",
            name="ck_runtime_settings_retention_jobs_keep_transcripts",
        ),
        sa.CheckConstraint(
            "retention_job_days = 0 OR retention_job_days >= retention_transcript_days",
            name="ck_runtime_settings_retention_jobs_not_shorter",
        ),
        sa.CheckConstraint(
            "retention_audit_days = 0 OR retention_audit_network_days <= retention_audit_days",
            name="ck_runtime_settings_retention_network_within_audit",
        ),
        sa.CheckConstraint(
            "retention_inactive_account_days = 0 OR retention_inactive_account_days >= 30",
            name="ck_runtime_settings_retention_inactive_minimum",
        ),
    )

    op.create_table(
        "retention_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("counts", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("errors", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "trigger IN ('schedule', 'manual', 'cli')", name="ck_retention_runs_trigger"
        ),
        sa.CheckConstraint("mode IN ('off', 'dry_run', 'on')", name="ck_retention_runs_mode"),
    )
    op.create_index("ix_retention_runs_started_at", "retention_runs", ["started_at"])

    # now() is the transaction start: every existing account gets the same,
    # current time (no table rewrite, now() is not volatile).
    op.add_column(
        "users",
        sa.Column(
            "last_activity_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.add_column(
        "users", sa.Column("deletion_requested_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "users",
        sa.Column("notify_on_completion", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.execute("CREATE TYPE approval_status AS ENUM ('pending', 'approved', 'rejected')")
    op.add_column(
        "users",
        sa.Column("approval_status", _approval_status, nullable=False, server_default="approved"),
    )

    op.add_column("jobs", sa.Column("media_purged_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "jobs", sa.Column("artifacts_purged_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index("ix_jobs_finished_at", "jobs", ["finished_at"])

    # Seed the row in SQL, so that the "accounts exist" decision also holds in
    # offline (--sql) mode: an upgrade starts in dry_run at most, with the preview
    # flag; a fresh installation takes the environment's mode.
    env_mode, values, pilot_mode = _env_seed()
    if env_mode not in _MODES:
        raise ValueError(f"unknown retention mode {env_mode!r}")
    upgrade_mode = "off" if env_mode == "off" else "dry_run"
    has_accounts = sa.exists().select_from(sa.table("users"))
    names = ["id", "retention_mode", "retention_preview_required", "pilot_mode", *values]
    row = sa.select(
        sa.literal(1, sa.SmallInteger()),
        sa.case((has_accounts, sa.literal(upgrade_mode)), else_=sa.literal(env_mode)),
        has_accounts,
        sa.literal(pilot_mode, sa.Boolean()),
        *(
            sa.literal(value, sa.Boolean() if isinstance(value, bool) else sa.Integer())
            for value in values.values()
        ),
    )
    target = sa.table("runtime_settings", *(sa.column(name) for name in names))
    op.execute(sa.insert(target).from_select(names, row))


def downgrade() -> None:
    # Two states the older code cannot hold must not be dropped silently:
    # - an account being erased (Art. 17 request confirmed) would lose its mark,
    #   and the older code has nothing to finish the erasure with, so refuse;
    # - an account waiting for approval (pilot mode) would become a fully
    #   usable account, so it is disabled ("rejected" ones already are).
    # A DO block, so the check also holds in offline (--sql) mode.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM users WHERE deletion_requested_at IS NOT NULL) THEN
                RAISE EXCEPTION
                    'accounts are being erased; run make finish-erasures, then downgrade';
            END IF;
        END
        $$
        """
    )
    op.execute("UPDATE users SET disabled = true WHERE approval_status <> 'approved'")
    op.drop_index("ix_jobs_finished_at", table_name="jobs")
    op.drop_column("jobs", "artifacts_purged_at")
    op.drop_column("jobs", "media_purged_at")
    op.drop_column("users", "approval_status")
    op.execute("DROP TYPE IF EXISTS approval_status")
    op.drop_column("users", "notify_on_completion")
    op.drop_column("users", "deletion_requested_at")
    op.drop_column("users", "last_activity_at")
    op.drop_index("ix_retention_runs_started_at", table_name="retention_runs")
    op.drop_table("retention_runs")
    op.drop_table("runtime_settings")
