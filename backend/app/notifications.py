"""Optional e-mail notifications (sent by the worker when a job finishes).

Enabled only when SMTP is configured (see Settings.notifications_enabled). Sending
is best-effort: a failure is logged but never affects the job outcome.
"""

from __future__ import annotations

import smtplib
from email.message import EmailMessage

from app.config import settings
from app.logging_config import get_logger

log = get_logger("notifications")

_STATUS_DE = {
    "succeeded": "fertiggestellt",
    "failed": "fehlgeschlagen",
}


def _job_url(job_id: str) -> str:
    return f"{settings.app_public_url.rstrip('/')}/jobs/{job_id}"


def send_job_done_email(to_email: str, *, job_id: str, filename: str | None, status: str) -> None:
    if not settings.notifications_enabled or not to_email:
        return

    status_de = _STATUS_DE.get(status, status)
    name = filename or "Ihre Aufnahme"
    subject = f"Transkription {status_de}: {name}"
    body = (
        "Hallo,\n\n"
        f"die Transkription von {name} wurde {status_de}.\n\n"
        f"Ergebnis öffnen:\n{_job_url(job_id)}\n\n"
        f"Diese E-Mail wurde automatisch von {settings.brand_name} "
        f"({settings.brand_org}) gesendet.\n"
    )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.smtp_from
    msg["To"] = to_email
    msg.set_content(body)

    try:
        if settings.smtp_ssl:
            with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=15) as s:
                _login_and_send(s, msg)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as s:
                if settings.smtp_starttls:
                    s.starttls()
                _login_and_send(s, msg)
        log.info("notification_sent", to=to_email, job_id=job_id, status=status)
    except Exception as exc:  # noqa: BLE001 — never let notification break a job
        log.warning("notification_failed", job_id=job_id, error=str(exc))


def _login_and_send(server: smtplib.SMTP, msg: EmailMessage) -> None:
    if settings.smtp_user:
        server.login(settings.smtp_user, settings.smtp_password)
    server.send_message(msg)
