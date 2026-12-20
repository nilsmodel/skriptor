"""the operator's privacy notice and imprint links in the runtime settings

Admins set the links to the operator's privacy notice and imprint (decision
D15) in the admin area instead of the environment. Additive: it deletes
nothing and changes no existing value.

- ``runtime_settings``: ``privacy_url`` and ``imprint_url`` (at most 2048
  characters, NOT NULL, default ``''`` = no link). The existing row takes
  ``PRIVACY_URL`` and ``IMPRINT_URL``, so an installation links the same pages
  after the upgrade. After that the row applies, unless
  ``LEGAL_LINKS_LOCKED=true`` keeps the environment authoritative.

The seed reads the environment through the app settings (as revision 0003
does), which refuse any value that is no absolute http(s) URL or path on this
host (app/config.py, ``is_safe_link``), in every process and here alike.

The previous release works on this schema: its model does not know the two
columns, and a row it seeds (a missing row) gets the server default; it takes
the links from the environment anyway. The downgrade drops both columns, so
links set only in the admin area are lost: the older release links what
``PRIVACY_URL`` and ``IMPRINT_URL`` say.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-20
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen here: the width of the columns as of this revision (LEGAL_LINK_MAX_LENGTH).
_MAX_LENGTH = 2048
_COLUMNS = ("privacy_url", "imprint_url")


def _env_seed() -> dict[str, str]:
    """``PRIVACY_URL`` and ``IMPRINT_URL`` from the app settings (validated there)."""
    from app.config import settings  # only when the revision runs, not on `alembic history`

    return {name: getattr(settings, name, "") or "" for name in _COLUMNS}


def upgrade() -> None:
    for name in _COLUMNS:
        op.add_column(
            "runtime_settings",
            sa.Column(name, sa.String(_MAX_LENGTH), nullable=False, server_default=""),
        )
    # In SQL, so that the seed also holds in offline (--sql) mode. No row (it is seeded
    # on first use then, from the same environment): nothing to update.
    target = sa.table(
        "runtime_settings",
        sa.column("id", sa.SmallInteger()),
        *(sa.column(name, sa.String()) for name in _COLUMNS),
    )
    op.execute(sa.update(target).where(target.c.id == 1).values(**_env_seed()))


def downgrade() -> None:
    for name in reversed(_COLUMNS):
        op.drop_column("runtime_settings", name)
