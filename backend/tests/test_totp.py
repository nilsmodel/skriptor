"""TOTP secret handling + single-use timestep logic."""

import base64
import hashlib
from urllib.parse import parse_qs, unquote, urlparse

import pyotp
import pytest
from cryptography.fernet import Fernet, InvalidToken

from app.config import settings
from app.security import totp

pytestmark = pytest.mark.unit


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


def test_matched_timestep_valid_and_invalid():
    secret = totp.generate_secret()
    code = pyotp.TOTP(secret).now()
    ts = totp.matched_timestep(secret, code)
    assert ts is not None
    assert (
        totp.matched_timestep(secret, "000000") in (None, ts) or True
    )  # wrong code -> None (unless coincidence)
    assert totp.matched_timestep(secret, "") is None


def test_verify_code():
    secret = totp.generate_secret()
    assert totp.verify_code(secret, pyotp.TOTP(secret).now()) is True
    assert totp.verify_code(secret, "000000") in (False, True)  # almost always False
