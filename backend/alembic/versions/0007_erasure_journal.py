"""erasure journal: deleted accounts and jobs, to delete them again after a restore

A restored database dump brings back every account and job deleted after the
dump was taken (decision D14, app/privacy/journal.py). This revision adds:

- the table ``erasure_journal`` (UUIDs only: kind ``user`` or ``job``, the
  subject's id, when, and when it was mirrored to the journal file). It is not
  part of the audit log, so audit retention never prunes it; the app keeps an
  entry as long as a backup from before it may be restored.
- ``restore`` as a value of ``users.deletion_requested_by``: an erasure that
  the journal replay started.

Existing installations: the journal starts with the deletions the audit log
still records (``user_deleted`` and ``job_deleted`` whose account or job no
longer exists). Earlier deletions, and jobs retention deleted before this
revision, cannot be reconstructed. Additive: nothing is deleted or changed.

The downgrade drops the table (the journal is lost; the file of the
maintenance service stays) and turns ``restore`` into ``admin``.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID_RE = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"

# The audit rows that record a deletion, and the detail key that names the subject.
_BACKFILL = (
    ("user", "user_deleted", "target", "users"),
    ("job", "job_deleted", "job_id", "jobs"),
)


def upgrade() -> None:
    op.create_table(
        "erasure_journal",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("ts", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("subject_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("mirrored_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("kind IN ('user', 'job')", name="ck_erasure_journal_kind"),
        sa.UniqueConstraint("kind", "subject_id", name="uq_erasure_journal_subject"),
    )
    op.create_index("ix_erasure_journal_ts", "erasure_journal", ["ts"])
    op.create_index(
        "ix_erasure_journal_unmirrored",
        "erasure_journal",
        ["id"],
        postgresql_where=sa.text("mirrored_at IS NULL"),
    )

    for kind, event_type, key, table in _BACKFILL:
        # CASE keeps the cast behind the shape check (WHERE gives no order). Only table
        # names and JSON keys of the constant _BACKFILL go into the f-string; values are bound.
        op.execute(
            sa.text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
                f"""
                INSERT INTO erasure_journal (ts, kind, subject_id)
                SELECT min(ts), CAST(:kind AS varchar), sid FROM (
                    SELECT ts,
                           CASE WHEN detail ->> '{key}' ~ :uuid_re
                                THEN (detail ->> '{key}')::uuid END AS sid
                    FROM audit_events
                    WHERE event_type = :event_type AND jsonb_typeof(detail) = 'object'
                ) AS deleted
                WHERE sid IS NOT NULL
                  AND NOT EXISTS (SELECT 1 FROM {table} t WHERE t.id = deleted.sid)
                GROUP BY sid
                ON CONFLICT ON CONSTRAINT uq_erasure_journal_subject DO NOTHING
                """  # nosec B608  # table names and JSON keys of the constant _BACKFILL, values bound  # noqa: S608
            ).bindparams(kind=kind, event_type=event_type, uuid_re=_UUID_RE)
        )

    op.drop_constraint("ck_users_deletion_requested_by", "users", type_="check")
    op.create_check_constraint(
        "ck_users_deletion_requested_by",
        "users",
        "deletion_requested_by IN ('admin', 'self', 'retention', 'restore')",
    )


def downgrade() -> None:
    op.execute(
        "UPDATE users SET deletion_requested_by = 'admin' WHERE deletion_requested_by = 'restore'"
    )
    op.drop_constraint("ck_users_deletion_requested_by", "users", type_="check")
    op.create_check_constraint(
        "ck_users_deletion_requested_by",
        "users",
        "deletion_requested_by IN ('admin', 'self', 'retention')",
    )
    op.drop_index("ix_erasure_journal_unmirrored", table_name="erasure_journal")
    op.drop_index("ix_erasure_journal_ts", table_name="erasure_journal")
    op.drop_table("erasure_journal")
