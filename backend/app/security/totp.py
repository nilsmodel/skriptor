"""TOTP (RFC 6238) helpers for optional 2FA on local accounts (any role; not enforced).

The shared secret is encrypted at rest with a Fernet key derived (SHA-256) from
``app_secret_key`` — the same key that signs CSRF tokens, so changing it makes
stored TOTP secrets unreadable.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time

import pyotp
from cryptography.fernet import Fernet

from app.config import settings
from app.redis_client import ratelimit_redis

_WINDOW = 1  # ±1 step for clock skew


def _fernet() -> Fernet:
    digest = hashlib.sha256(settings.app_secret_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def generate_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, account_name: str) -> str:
    # The issuer is the label shown in the user's authenticator app, so it follows
    # the deployment's branding. Read at call time (not import time) so BRAND_NAME
    # applies. Changing it only affects NEW enrolments — the issuer is a display
    # label in the otpauth URI, so already-enrolled secrets keep verifying.
    return pyotp.TOTP(secret).provisioning_uri(name=account_name, issuer_name=settings.brand_name)


def verify_code(secret: str, code: str) -> bool:
    if not code:
        return False
    return pyotp.TOTP(secret).verify(code, valid_window=_WINDOW)


def matched_timestep(secret: str, code: str) -> int | None:
    """Return the timestep a valid code belongs to (for single-use tracking), or None."""
    if not code:
        return None
    totp = pyotp.TOTP(secret)
    now = int(time.time())
    for offset in range(-_WINDOW, _WINDOW + 1):
        t = now + offset * totp.interval
        if hmac.compare_digest(totp.at(t), str(code)):
            return t // totp.interval
    return None


async def consume_code(user_id: str, secret: str, code: str) -> bool:
    """Verify a TOTP code AND enforce single use — a code (timestep) already used
    for this user is rejected, defeating replay within the acceptance window."""
    ts = matched_timestep(secret, code)
    if ts is None:
        return False
    r = ratelimit_redis()
    key = f"totp_used:{user_id}"
    last = await r.get(key)
    if last is not None and int(last) >= ts:
        return False
    await r.set(key, ts, ex=180)
    return True


def encrypt_secret(secret: str) -> bytes:
    return _fernet().encrypt(secret.encode())


def decrypt_secret(blob: bytes) -> str:
    return _fernet().decrypt(blob).decode()
