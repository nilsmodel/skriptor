"""T87-12: completion e-mails without the filename by default, a per-account switch,
and no recipient address in the log."""

from __future__ import annotations

import io
import json

import pytest
import structlog
from sqlalchemy import select

from app import notifications
from app.config import settings
from app.db import SyncSessionLocal
from app.models import User

ORIGIN = "http://testserver"
JOB = "3f2c1a4e-0000-4000-8000-000000000001"


@pytest.fixture
def smtp(monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from", "skriptor@example.com")
    monkeypatch.setattr(settings, "smtp_starttls", False)


@pytest.mark.unit
def test_message_without_filename_by_default(smtp):
    msg = notifications.build_message(
        "alice@example.com", job_id=JOB, filename="Gespräch Müller.m4a", status="succeeded"
    )
    assert msg["Subject"] == "Transkription fertiggestellt"
    body = msg.get_content()
    assert "Müller" not in body and "m4a" not in body
    assert "Ihre Transkription wurde fertiggestellt." in body
    assert f"/jobs/{JOB}" in body
    assert "Kontoeinstellungen" in body  # how to switch them off


@pytest.mark.unit
def test_filename_only_when_configured(smtp, monkeypatch):
    monkeypatch.setattr(settings, "notify_include_filename", True)
    msg = notifications.build_message(
        "alice@example.com",
        job_id=JOB,
        filename="Termin\r\nBcc: x@example.com.wav",
        status="failed",
    )
    # Never a header injection: line breaks of a filename collapse to blanks.
    assert msg["Subject"] == "Transkription fehlgeschlagen: Termin Bcc: x@example.com.wav"
    assert msg["Bcc"] is None


@pytest.mark.unit
def test_log_lines_name_the_job_not_the_recipient(smtp, monkeypatch):
    buf = io.StringIO()
    structlog.configure(
        processors=[structlog.processors.JSONRenderer()],
        logger_factory=structlog.PrintLoggerFactory(file=buf),
        cache_logger_on_first_use=False,
    )
    sent: list = []

    class _SMTP:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def send_message(self, msg):
            sent.append(msg)

    try:
        monkeypatch.setattr(notifications.smtplib, "SMTP", _SMTP)
        notifications.send_job_done_email(
            "alice@example.com", job_id=JOB, filename="a.wav", status="succeeded"
        )

        class _Failing(_SMTP):
            def send_message(self, msg):
                raise OSError("550 <alice@example.com>: mailbox unavailable")

        monkeypatch.setattr(notifications.smtplib, "SMTP", _Failing)
        notifications.send_job_done_email(
            "alice@example.com", job_id=JOB, filename="a.wav", status="succeeded"
        )
    finally:
        structlog.reset_defaults()
    assert len(sent) == 1
    lines = [json.loads(line) for line in buf.getvalue().splitlines()]
    assert [line["event"] for line in lines] == ["notification_sent", "notification_failed"]
    assert lines[1]["error"] == "OSError"
    assert "alice@example.com" not in buf.getvalue()


# ---- the account's switch (PATCH /api/account/preferences) ------------------------------
def _notify_on_completion(user_id) -> bool:
    with SyncSessionLocal() as db:
        return db.execute(select(User.notify_on_completion).where(User.id == user_id)).scalar_one()


@pytest.mark.asyncio
async def test_account_switches_notifications_off_and_on(client, create_user, login, csrf_headers):
    user = create_user()
    await login(client, user)
    assert (await client.get("/api/auth/me")).json()["notify_on_completion"] is True

    r = await client.patch(
        "/api/account/preferences",
        json={"notify_on_completion": False},
        headers=csrf_headers(client),
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"notify_on_completion": False}
    assert _notify_on_completion(user.id) is False
    assert (await client.get("/api/auth/me")).json()["notify_on_completion"] is False

    r = await client.patch(
        "/api/account/preferences",
        json={"notify_on_completion": True},
        headers=csrf_headers(client),
    )
    assert r.json() == {"notify_on_completion": True}
    # An empty update changes nothing.
    r = await client.patch("/api/account/preferences", json={}, headers=csrf_headers(client))
    assert r.json() == {"notify_on_completion": True}


@pytest.mark.asyncio
async def test_preferences_need_csrf_and_known_fields(client, create_user, login, csrf_headers):
    user = create_user()
    await login(client, user)
    r = await client.patch(
        "/api/account/preferences", json={"notify_on_completion": False}, headers={"Origin": ORIGIN}
    )
    assert r.status_code == 403
    r = await client.patch(
        "/api/account/preferences", json={"role": "admin"}, headers=csrf_headers(client)
    )
    assert r.status_code == 422
    assert _notify_on_completion(user.id) is True


@pytest.mark.asyncio
async def test_preferences_need_a_session(client):
    r = await client.patch(
        "/api/account/preferences", json={"notify_on_completion": False}, headers={"Origin": ORIGIN}
    )
    assert r.status_code == 401
