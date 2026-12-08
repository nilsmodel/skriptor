"""TOTP secret handling + single-use timestep logic."""

import base64
import hashlib
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlparse

import pyotp
import pytest
from cryptography.fernet import Fernet, InvalidToken

from app.config import settings
from app.security import totp

pytestmark = pytest.mark.unit

# Fixed secret + clock: the codes for the steps -3..+3 around _NOW are all distinct,
# so no assertion below depends on luck.
_SECRET = "JBSWY3DPEHPK3PXP"  # nosec B105  # published example TOTP secret
_NOW = 1_700_000_010
_STEP = 30


def test_generate_and_encrypt_roundtrip():
    secret = totp.generate_secret()
    blob = totp.encrypt_secret(secret)
    assert blob != secret.encode()
    assert totp.decrypt_secret(blob) == secret


def _legacy_blob(secret: str) -> bytes:
    """A blob as stored before the key separation (Fernet key sha256(app_secret_key))."""
    key = base64.urlsafe_b64encode(hashlib.sha256(settings.app_secret_key.encode()).digest())
    return Fernet(key).encrypt(secret.encode())


def test_secrets_stored_before_key_separation_stay_readable():
    secret = totp.generate_secret()
    assert totp.decrypt_secret(_legacy_blob(secret)) == secret


def test_new_secrets_use_the_totp_subkey():
    secret = totp.generate_secret()
    blob = totp.encrypt_secret(secret)
    assert totp._current_fernet().decrypt(blob).decode() == secret
    with pytest.raises(InvalidToken):
        totp._legacy_fernet().decrypt(blob)


def test_foreign_secret_raises_invalid_token():
    # e.g. app_secret_key changed or the database comes from another instance
    foreign = Fernet(Fernet.generate_key()).encrypt(b"JBSWY3DPEHPK3PXP")
    with pytest.raises(InvalidToken):
        totp.decrypt_secret(foreign)


def test_provisioning_uri_issuer_follows_branding():
    """The label shown in the user's authenticator app must be the configured brand."""
    uri = totp.provisioning_uri(totp.generate_secret(), "user@example.com")
    assert uri.startswith("otpauth://totp/")

    parsed = urlparse(uri)
    # Issuer appears twice in an otpauth URI: as the label prefix and as a query
    # parameter. Both must be the deployment's brand name, not a hard-coded string.
    assert parse_qs(parsed.query)["issuer"] == [settings.brand_name]
    label = unquote(parsed.path.lstrip("/"))
    assert label == f"{settings.brand_name}:user@example.com"


def test_matched_timestep_valid_and_invalid(monkeypatch):
    # Pin only the clock app.security.totp reads.
    monkeypatch.setattr(totp, "time", SimpleNamespace(time=lambda: _NOW))
    gen = pyotp.TOTP(_SECRET)
    assert totp.matched_timestep(_SECRET, gen.at(_NOW)) == _NOW // _STEP
    # One step of clock skew either way is accepted, and the code's own step is returned.
    assert totp.matched_timestep(_SECRET, gen.at(_NOW - _STEP)) == _NOW // _STEP - 1
    assert totp.matched_timestep(_SECRET, gen.at(_NOW + _STEP)) == _NOW // _STEP + 1
    # Codes from outside the window, and empty input, match nothing.
    assert totp.matched_timestep(_SECRET, gen.at(_NOW - 2 * _STEP)) is None
    assert totp.matched_timestep(_SECRET, gen.at(_NOW + 2 * _STEP)) is None
    assert totp.matched_timestep(_SECRET, "") is None


def test_verify_code():
    secret = totp.generate_secret()
    gen = pyotp.TOTP(secret)
    assert totp.verify_code(secret, gen.now()) is True
    # A code valid for no step near "now" (+-2 steps also covers a step change mid-test).
    near = {gen.at(time.time() + k * _STEP) for k in range(-2, 3)}
    wrong = next(
        c for c in ("000000", "111111", "222222", "333333", "444444", "555555") if c not in near
    )
    assert totp.verify_code(secret, wrong) is False
    assert totp.verify_code(secret, "") is False
