"""Pseudonymous references to e-mail addresses.

``email_ref`` is an HMAC-SHA256 of the normalised address under its own HKDF
subkey of ``app_secret_key`` (``keys.AUDIT_EMAIL_REF``), shortened to 128 bits.
A record that has to point at an address without storing it keeps the reference;
whoever knows the address (and the secret) can compute it again and search for
it. Without the secret the reference reveals nothing, and it is stable only as
long as ``app_secret_key`` stays the same.
"""

from __future__ import annotations

import hashlib
import hmac

from app.security.keys import AUDIT_EMAIL_REF, subkey


def email_ref(email: str) -> str:
    """32 hex characters for the address (case and surrounding blanks ignored)."""
    normalised = email.strip().lower().encode()
    return hmac.new(subkey(AUDIT_EMAIL_REF), normalised, hashlib.sha256).hexdigest()[:32]
