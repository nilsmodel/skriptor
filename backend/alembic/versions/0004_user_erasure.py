"""who requested an account's erasure

The erasure of an account runs in two phases (app/privacy/erasure.py): phase 1
marks the account (``deletion_requested_at``, already added by 0003), phase 2
deletes it once no worker holds one of its jobs any more, possibly much later
and from another process. ``users.deletion_requested_by`` keeps who asked for
it (``admin``, ``self`` or ``retention``) for the final ``user_deleted`` audit
event in between.

Additive: a nullable column, NULL for every existing row. The downgrade drops
it again.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("deletion_requested_by", sa.String(16), nullable=True))
    op.create_check_constraint(
        "ck_users_deletion_requested_by",
        "users",
        "deletion_requested_by IN ('admin', 'self', 'retention')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_users_deletion_requested_by", "users", type_="check")
    op.drop_column("users", "deletion_requested_by")
