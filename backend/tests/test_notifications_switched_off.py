"""Completion mails go out only with SMTP configured (host and sender) and a recipient;
otherwise nothing is sent and nothing is logged."""

from __future__ import annotations

import pytest
from structlog.testing import capture_logs

from app import notifications
from app.config import settings

pytestmark = pytest.mark.unit

JOB = "3f2c1a4e-0000-4000-8000-000000000002"


@pytest.fixture
def outbox(monkeypatch) -> list:
    sent: list = []
    monkeypatch.setattr(notifications, "_send", sent.extend)
    return sent


@pytest.mark.parametrize(
    ("host", "sender", "recipient", "delivered"),
    [
        ("smtp.example.com", "skriptor@example.com", "alice@example.com", True),
        ("", "skriptor@example.com", "alice@example.com", False),
        ("smtp.example.com", "", "alice@example.com", False),
        ("smtp.example.com", "skriptor@example.com", "", False),
    ],
)
def test_completion_mail_needs_smtp_and_a_recipient(
    outbox, monkeypatch, host, sender, recipient, delivered
):
    monkeypatch.setattr(settings, "smtp_host", host)
    monkeypatch.setattr(settings, "smtp_from", sender)
    with capture_logs() as logs:
        notifications.send_job_done_email(recipient, job_id=JOB, filename=None, status="failed")
    if delivered:
        assert [m["To"] for m in outbox] == [recipient]
        assert [e["event"] for e in logs] == ["notification_sent"]
    else:
        assert outbox == []
        assert logs == []
