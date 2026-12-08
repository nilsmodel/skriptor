"""re-encrypt stored TOTP secrets under their own HKDF subkey (key separation)

Up to 0.2.0 the Fernet key for ``users.totp_secret_enc`` was sha256(app_secret_key),
while the same app_secret_key also keyed the CSRF HMAC. The app now derives one
subkey per purpose (app/security/keys.py) and keeps reading the old key as a
fallback. This revision moves every stored secret to the subkey; the downgrade
moves them back, so that the previous release can read them again.

Data only, no schema change. It needs the deployment's app_secret_key (the
migrate service gets it as a secret). The key derivation is frozen here on
purpose, independent of later changes to app/security/keys.py. A secret that
neither key decrypts (app_secret_key changed, database from another instance)
is left as it is and logged by user id.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-02
"""

from __future__ import annotations

import base64
import hashlib
import logging
from collections.abc import Sequence

import sqlalchemy as sa
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy.dialects import postgresql

from alembic import context, op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

log = logging.getLogger("alembic.runtime.migration")

_users = sa.table(
    "users",
    sa.column("id", postgresql.UUID(as_uuid=True)),
    sa.column("totp_secret_enc", sa.LargeBinary()),
)


def _fernets() -> tuple[Fernet, Fernet]:
    """(subkey, legacy): the TOTP Fernet keys after and before key separation."""
    from app.config import settings  # only when the revision runs, not on `alembic history`

    master = settings.app_secret_key.encode()
    hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"skriptor/totp-fernet/v1")
    subkey = Fernet(base64.urlsafe_b64encode(hkdf.derive(master)))
    legacy = Fernet(base64.urlsafe_b64encode(hashlib.sha256(master).digest()))
    return subkey, legacy


def _reencrypt(target: Fernet, source: Fernet) -> None:
    """Re-encrypt every stored secret that ``source`` reads under ``target``."""
    if context.is_offline_mode():
        # Decryption needs the rows; the app still reads both keys meanwhile.
        log.warning("TOTP secrets are not re-encrypted in offline (--sql) mode")
        return
    conn = op.get_bind()
    rows = conn.execute(
        sa.select(_users.c.id, _users.c.totp_secret_enc).where(
            _users.c.totp_secret_enc.is_not(None)
        )
    ).all()
    both = MultiFernet([target, source])  # rotate() encrypts with the first key
    moved = unreadable = 0
    for user_id, blob in rows:
        try:
            target.decrypt(blob)
            continue  # already under the target key
        except InvalidToken:
            pass
        try:
            new_blob = both.rotate(blob)
        except InvalidToken:
            unreadable += 1
            # Logs the user's ID only: no secret, no key (the rule reacts to the word).
            log.warning(  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
                "TOTP secret of user %s is unreadable with app_secret_key, left as is", user_id
            )
            continue
        conn.execute(_users.update().where(_users.c.id == user_id).values(totp_secret_enc=new_blob))
        moved += 1
    log.info("TOTP secrets: %d re-encrypted, %d unreadable", moved, unreadable)


def upgrade() -> None:
    subkey, legacy = _fernets()
    _reencrypt(subkey, legacy)


def downgrade() -> None:
    subkey, legacy = _fernets()
    _reencrypt(legacy, subkey)
