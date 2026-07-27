"""Password hashing with Argon2id (OWASP 2026 recommendation).

Parameters meet/exceed the OWASP floor (m=19456, t=2). ``verify_password``
transparently rehashes when parameters change (``verify_and_update``).
"""

from __future__ import annotations

from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

# m=64 MiB, t=3, p=1
_hasher = PasswordHash(
    (
        Argon2Hasher(
            time_cost=3,
            memory_cost=65536,
            parallelism=1,
        ),
    )
)

# Basic policy (NIST 800-63B): length-based, no forced composition/rotation.
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> tuple[bool, str | None]:
    """Return (is_valid, updated_hash_or_None).

    ``updated_hash`` is non-None when the stored hash used weaker parameters and
    should be replaced with the returned value.
    """
    if not password_hash:
        return False, None
    return _hasher.verify_and_update(password, password_hash)


def validate_password_policy(password: str) -> list[str]:
    """Return a list of policy violations (empty == acceptable)."""
    errors: list[str] = []
    if len(password) < MIN_PASSWORD_LENGTH:
        errors.append(f"Passwort muss mindestens {MIN_PASSWORD_LENGTH} Zeichen lang sein.")
    if len(password) > MAX_PASSWORD_LENGTH:
        errors.append(f"Passwort darf höchstens {MAX_PASSWORD_LENGTH} Zeichen lang sein.")
    return errors
