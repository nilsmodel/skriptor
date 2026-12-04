"""data minimisation of stored data: SSO display names, e-mail addresses in audit rows

The app no longer stores two kinds of personal data it does not need; this
revision applies that to the data already stored, so the change does not only
hold for new rows:

- ``users.display_name`` of SSO accounts (``identity_provider = 'keycloak'``)
  becomes NULL (decision D16). The IdP's display name was never shown; local
  accounts keep theirs ("Administrator").
- ``audit_events``: a top-level ``email`` in ``detail`` (failed and locked
  logins, re-authentication failures, SSO provisioning) is replaced by
  ``email_ref``, the address's pseudonymous HMAC reference (decision D8,
  app/security/pseudonym.py). The rows themselves stay, with every other
  field; ``python -m app.manage audit-ref --email …`` finds them by address.

Data only, no schema change, no row is deleted. It needs the deployment's
app_secret_key (the migrate service gets it as a secret); the derivation is
frozen here on purpose, independent of later changes to app/security/keys.py.
In offline (``--sql``) mode only the display names are cleared: the references
need the rows (logged).

The downgrade changes nothing: neither value can be restored (the display
name returns from the IdP only if a later version stores it again; the
reference cannot be reversed). The previous release works with both.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-03
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from collections.abc import Callable, Sequence

import sqlalchemy as sa
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy.dialects import postgresql

from alembic import context, op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

log = logging.getLogger("alembic.runtime.migration")

_BATCH = 2000

_audit = sa.table(
    "audit_events",
    sa.column("id", postgresql.UUID(as_uuid=True)),
    sa.column("detail", postgresql.JSONB()),
)


def email_ref_function(master_secret: str) -> Callable[[str], str]:
    """The e-mail reference under ``master_secret`` (frozen copy of
    app/security/pseudonym.py with the HKDF label ``audit-email/v1``)."""
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"skriptor/audit-email/v1"
    ).derive(master_secret.encode())

    def ref(email: str) -> str:
        return hmac.new(key, email.strip().lower().encode(), hashlib.sha256).hexdigest()[:32]

    return ref


def _pseudonymise_audit_emails() -> int:
    from app.config import settings  # only when the revision runs, not on `alembic history`

    ref = email_ref_function(settings.app_secret_key)
    conn = op.get_bind()
    has_email = sa.and_(
        sa.func.jsonb_typeof(_audit.c.detail) == "object",
        sa.func.jsonb_typeof(_audit.c.detail["email"]) == "string",
    )
    update = (
        sa.update(_audit)
        .where(_audit.c.id == sa.bindparam("row_id"))
        .values(detail=sa.bindparam("new_detail", type_=postgresql.JSONB()))
    )
    converted = 0
    last = None
    while True:
        stmt = sa.select(_audit.c.id, _audit.c.detail).where(has_email)
        if last is not None:
            stmt = stmt.where(_audit.c.id > last)
        rows = conn.execute(stmt.order_by(_audit.c.id).limit(_BATCH)).all()
        if not rows:
            return converted
        params = []
        for row_id, detail in rows:
            new = {k: v for k, v in detail.items() if k != "email"}
            new.setdefault("email_ref", ref(detail["email"]))
            params.append({"row_id": row_id, "new_detail": new})
        conn.execute(update, params)
        converted += len(params)
        last = rows[-1][0]


def upgrade() -> None:
    op.execute(
        "UPDATE users SET display_name = NULL "
        "WHERE identity_provider = 'keycloak' AND display_name IS NOT NULL"
    )
    if context.is_offline_mode():
        log.warning("e-mail addresses in audit rows are not pseudonymised in offline (--sql) mode")
        return
    converted = _pseudonymise_audit_emails()
    if converted:
        log.info("audit rows with an e-mail address pseudonymised: %d", converted)


def downgrade() -> None:
    # Neither the display names nor the addresses can be restored (see above).
    pass
