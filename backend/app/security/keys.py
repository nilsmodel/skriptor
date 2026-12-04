"""Purpose-bound subkeys of ``app_secret_key`` (HKDF-SHA256, RFC 5869).

Each use of the master secret gets its own key through a distinct HKDF ``info``
label, so the key that signs CSRF tokens is never the key that encrypts TOTP
secrets. The labels are part of the stored data format: changing one (or
``app_secret_key``) yields a different key. Introduce a new ``/vN`` label only
together with a fallback or migration for data protected under the old one.
"""

from __future__ import annotations

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import settings

# Fernet key for TOTP secrets at rest (also frozen in alembic revision 0002).
TOTP_FERNET = "totp-fernet/v1"
# HMAC key for the double-submit CSRF tokens.
CSRF_HMAC = "csrf-hmac/v1"
# HMAC key for pseudonymous e-mail references (app/security/pseudonym.py).
AUDIT_EMAIL_REF = "audit-email/v1"


def subkey(purpose: str, length: int = 32) -> bytes:
    """The ``length``-byte key for ``purpose`` (one of the labels above)."""
    # A fresh HKDF object per call: an instance can derive only once.
    return HKDF(
        algorithm=hashes.SHA256(),
        length=length,
        salt=None,  # RFC 5869 §3.1: optional; the master secret is random (make secrets)
        info=f"skriptor/{purpose}".encode(),
    ).derive(settings.app_secret_key.encode())
