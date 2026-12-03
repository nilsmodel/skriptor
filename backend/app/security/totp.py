"""TOTP (RFC 6238) helpers for optional 2FA on local accounts (any role; not enforced).

The shared secret is encrypted at rest (Fernet) with its own HKDF subkey of
``app_secret_key`` (app.security.keys), separate from the CSRF key. Secrets written
before that separation (key sha256(app_secret_key)) stay readable; alembic revision
0002 re-encrypts them. Changing ``app_secret_key`` makes stored TOTP secrets
unreadable.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
import unicodedata

import pyotp
from cryptography.fernet import Fernet, MultiFernet

from app.config import settings
from app.redis_client import ratelimit_redis
from app.security.keys import TOTP_FERNET, subkey

_WINDOW = 1  # ±1 step for clock skew


def _current_fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(subkey(TOTP_FERNET)))


def _legacy_fernet() -> Fernet:
    # Key before the separation; decrypt-only fallback for older blobs.
    digest = hashlib.sha256(settings.app_secret_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _fernet() -> MultiFernet:
    # Encrypts with the first key, decrypts with whichever key matches.
    return MultiFernet([_current_fernet(), _legacy_fernet()])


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
    # NFKC like pyotp's verify(), then compare bytes: on str, compare_digest raises
    # TypeError for non-ASCII input (a 500 instead of a rejection). surrogatepass is a
    # safeguard for direct callers: over HTTP, request validation already rejects a
    # lone surrogate (which strict UTF-8 cannot encode) before it gets here.
    given = unicodedata.normalize("NFKC", str(code)).encode("utf-8", "surrogatepass")
    for offset in range(-_WINDOW, _WINDOW + 1):
        t = now + offset * totp.interval
        if hmac.compare_digest(totp.at(t).encode(), given):
            return t // totp.interval
    return None


# Compare-and-set in one server-side step: parallel requests carrying the same code
# cannot both read the old marker before either writes the new one.
_CONSUME_LUA = """
local last = redis.call('GET', KEYS[1])
if last and tonumber(last) >= tonumber(ARGV[1]) then
  return 0
end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
return 1
"""


async def consume_code(user_id: str, secret: str, code: str) -> bool:
    """Verify a TOTP code AND enforce single use — a code (timestep) already used
    for this user is rejected, defeating replay within the acceptance window.
    Every path that accepts a code (login, enable, disable) must go through here."""
    ts = matched_timestep(secret, code)
    if ts is None:
        return False
    used = await ratelimit_redis().eval(_CONSUME_LUA, 1, f"totp_used:{user_id}", ts, 180)
    return bool(used)


def encrypt_secret(secret: str) -> bytes:
    return _fernet().encrypt(secret.encode())


def decrypt_secret(blob: bytes) -> str:
    """Raises cryptography.fernet.InvalidToken if neither key decrypts ``blob``."""
    return _fernet().decrypt(blob).decode()
