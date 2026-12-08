"""Have-I-Been-Pwned range check (k-anonymity).

Only the first 5 hex chars of the password's SHA-1 are sent; the full hash never
leaves the process. Fails open (returns False) on network errors so the outbound
dependency can't lock users out.
"""

from __future__ import annotations

import hashlib

import httpx

from app.logging_config import get_logger

log = get_logger(__name__)
_API = "https://api.pwnedpasswords.com/range/"


async def is_password_pwned(password: str) -> bool:
    # The range API is keyed by SHA-1 (a lookup key, not a password hash), so the
    # digest is marked as not used for security; it also works on FIPS builds.
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1
    digest = hashlib.sha1(password.encode(), usedforsecurity=False).hexdigest().upper()
    prefix, suffix = digest[:5], digest[5:]
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(f"{_API}{prefix}", headers={"Add-Padding": "true"})
        if resp.status_code != 200:
            return False
        for line in resp.text.splitlines():
            hash_suffix, _, _count = line.partition(":")
            if hash_suffix.strip().upper() == suffix:
                return True
    except Exception as exc:  # noqa: BLE001 — fail open
        log.warning("hibp_check_failed", error=str(exc))
    return False
