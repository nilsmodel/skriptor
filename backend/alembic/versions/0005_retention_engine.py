"""retention engine: age of unconfirmed TOTP setups, index on jobs.input_key

- ``users.totp_setup_at``: when a TOTP secret that is not confirmed yet was
  stored. Retention clears such secrets a day later; ``updated_at`` cannot tell
  that age, because every sign-in bumps it. Existing unconfirmed secrets get the
  time of this migration, so they are cleared no earlier than a day after the
  upgrade (and only once an admin has activated retention).
- ``ix_jobs_input_key``: retention looks jobs up by their upload (media shared by
  several jobs, stored objects that no job references).

Additive: it deletes nothing. The downgrade drops both again.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("totp_setup_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        "UPDATE users SET totp_setup_at = now() "
        "WHERE totp_enabled = false AND totp_secret_enc IS NOT NULL"
    )
    op.create_index("ix_jobs_input_key", "jobs", ["input_key"])


def downgrade() -> None:
    op.drop_index("ix_jobs_input_key", table_name="jobs")
    op.drop_column("users", "totp_setup_at")
