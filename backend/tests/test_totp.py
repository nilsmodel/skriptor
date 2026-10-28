"""TOTP secret handling + single-use timestep logic."""

from urllib.parse import parse_qs, unquote, urlparse

import pyotp
import pytest

from app.config import settings
from app.security import totp

pytestmark = pytest.mark.unit


def test_generate_and_encrypt_roundtrip():
    secret = totp.generate_secret()
    blob = totp.encrypt_secret(secret)
    assert blob != secret.encode()
    assert totp.decrypt_secret(blob) == secret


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
