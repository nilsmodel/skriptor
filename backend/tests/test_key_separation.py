"""Key separation upgrade path: TOTP secrets and sessions created before it keep
working (no new login, no new 2FA enrolment), and alembic revision 0002 moves
stored TOTP secrets to the subkey and back."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import pathlib

import pyotp
import pytest
import redis
from alembic.config import Config
from cryptography.fernet import Fernet
from sqlalchemy import select

from alembic import command
from app.config import settings
from app.db import SyncSessionLocal
from app.models import User
from app.security import totp
from tests.conftest import TOTP_SECRET

ORIGIN = "http://testserver"
SID_COOKIE = settings.effective_cookie_name
CSRF_COOKIE = settings.effective_csrf_cookie_name
_ALEMBIC_DIR = pathlib.Path(__file__).resolve().parent.parent / "alembic"


def _legacy_blob(secret: str) -> bytes:
    """A TOTP blob as stored before the key separation."""
    key = base64.urlsafe_b64encode(hashlib.sha256(settings.app_secret_key.encode()).digest())
    return Fernet(key).encrypt(secret.encode())


def _stored_blob(user) -> bytes | None:
    with SyncSessionLocal() as db:
        return db.execute(select(User.totp_secret_enc).where(User.id == user.id)).scalar_one()


def _alembic(action: str, revision: str) -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(_ALEMBIC_DIR))
    getattr(command, action)(cfg, revision)


@pytest.mark.asyncio
async def test_login_with_totp_secret_stored_before_key_separation(client, create_user, login):
    secret = pyotp.random_base32()
    user = create_user(totp_enabled=True, totp_secret_enc=_legacy_blob(secret))
    r = await login(client, user, totp_code=pyotp.TOTP(secret).now())
    assert r.status_code == 200, r.text
    assert r.json()["totp_enabled"] is True


@pytest.mark.asyncio
async def test_session_from_before_key_separation_keeps_its_csrf_token(
    client, create_user, login, csrf_headers
):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    sid = client.cookies.get(SID_COOKIE)
    r = redis.from_url(settings.redis_url(settings.redis_db_sessions), decode_responses=True)
    try:
        data = json.loads(r.get(f"sess:{sid}"))
        assert data.pop("csrf_key_version") == 2
        r.set(f"sess:{sid}", json.dumps(data), keepttl=True)  # as an older release stored it
    finally:
        r.close()
    # The cookie token the older release issued for this session (raw app_secret_key).
    legacy = hmac.new(
        settings.app_secret_key.encode(), f"{sid}:{data['csrf_secret']}".encode(), hashlib.sha256
    ).hexdigest()
    upload = {"filename": "audio.wav"}

    # The session is bound to the legacy key: a token under the new key does not fit ...
    r1 = await client.post("/api/uploads", json=upload, headers=csrf_headers(client))
    assert r1.status_code == 403
    # ... while the browser's existing token keeps working, without a new login.
    r2 = await client.post(
        "/api/uploads",
        json=upload,
        headers={
            "Origin": ORIGIN,
            "X-CSRF-Token": legacy,
            "Cookie": f"{SID_COOKIE}={sid}; {CSRF_COOKIE}={legacy}",
        },
    )
    assert r2.status_code == 200, r2.text

    # GET /auth/csrf hands out the token that fits the session's key version.
    r3 = await client.get("/api/auth/csrf")
    assert r3.json()["csrf_token"] == legacy
    assert client.cookies.get(CSRF_COOKIE) == legacy
    r4 = await client.post("/api/auth/logout", headers=csrf_headers(client))
    assert r4.status_code == 200, r4.text


def test_migration_0002_reencrypts_totp_secrets_and_back(create_user, caplog):
    secret_old, secret_new = pyotp.random_base32(), pyotp.random_base32()
    stored_old = create_user(totp_enabled=True, totp_secret_enc=_legacy_blob(secret_old))
    stored_new = create_user(totp_enabled=True, totp_secret_enc=totp.encrypt_secret(secret_new))
    foreign = Fernet(Fernet.generate_key()).encrypt(TOTP_SECRET.encode())
    unreadable = create_user(totp_enabled=True, totp_secret_enc=foreign)
    without = create_user()

    try:
        _alembic("downgrade", "0001")
        # Downgrade: everything under the legacy key, readable by the previous release.
        for user, secret in ((stored_old, secret_old), (stored_new, secret_new)):
            assert totp._legacy_fernet().decrypt(_stored_blob(user)).decode() == secret
    finally:
        with caplog.at_level(logging.INFO, logger="alembic"):
            _alembic("upgrade", "head")

    for user, secret in ((stored_old, secret_old), (stored_new, secret_new)):
        assert totp._current_fernet().decrypt(_stored_blob(user)).decode() == secret
    assert _stored_blob(unreadable) == foreign  # left as is, logged by id
    assert unreadable.id_str in caplog.text
    assert "2 re-encrypted, 1 unreadable" in caplog.text
    assert _stored_blob(without) is None
