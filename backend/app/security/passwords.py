"""Password hashing with Argon2id (OWASP 2026 recommendation).

Parameters meet/exceed the OWASP floor (m=19456, t=2). ``verify_password``
transparently rehashes when parameters change (``verify_and_update``).

Request handlers must use the ``*_async`` variants, which run Argon2 in a bounded
worker thread; the sync functions stay for the CLI (``app.manage``), the startup
bootstrap and tests.
"""

from __future__ import annotations

from anyio import CapacityLimiter, to_thread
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

# One Argon2 run takes ~0.1-0.3 s of CPU and allocates m=64 MiB. The *_async variants
# run it in a worker thread (argon2-cffi releases the GIL, so the single event loop
# keeps serving other requests) and at most this many at once, so a login burst cannot
# push the API process towards its container memory limit (API_MEM_LIMIT, 512M).
# A dedicated limiter, because the shared anyio default allows 40 threads (2.5 GiB).
_MAX_CONCURRENT_HASHES = 2
_HASH_LIMITER = CapacityLimiter(_MAX_CONCURRENT_HASHES)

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


async def hash_password_async(password: str) -> str:
    """``hash_password`` in a bounded worker thread (keeps the event loop free)."""
    return await to_thread.run_sync(hash_password, password, limiter=_HASH_LIMITER)


async def verify_password_async(
    password: str, password_hash: str | None
) -> tuple[bool, str | None]:
    """``verify_password`` in a bounded worker thread (keeps the event loop free).

    The thread is not abandoned when anyio cancels the caller (``abandon_on_cancel``
    stays False), so its limiter slot stays taken until Argon2 has really finished.
    """
    return await to_thread.run_sync(verify_password, password, password_hash, limiter=_HASH_LIMITER)


def validate_password_policy(password: str) -> list[str]:
    """Return a list of policy violations (empty == acceptable)."""
    errors: list[str] = []
    if len(password) < MIN_PASSWORD_LENGTH:
        errors.append(f"Passwort muss mindestens {MIN_PASSWORD_LENGTH} Zeichen lang sein.")
    if len(password) > MAX_PASSWORD_LENGTH:
        errors.append(f"Passwort darf höchstens {MAX_PASSWORD_LENGTH} Zeichen lang sein.")
    return errors
