"""Optional e-mail notifications.

Enabled only when SMTP is configured (see Settings.notifications_enabled).
Sending is best-effort: a failure is logged but never affects the job outcome
or the request that triggered it.

Two kinds, both kept small on purpose (the mail leaves the app's reach: SMTP
relays and mailboxes keep it):

- the worker's completion mail to a job's owner: status and link only. The
  recording's filename only with ``NOTIFY_INCLUDE_FILENAME=true``; never
  transcript content. Who gets one decides the worker
  (app/transcription/tasks.py, ``_collect_notify``);
- in pilot mode, the API's mail to admins that an account waits for approval
  (app/auth/approval.py): the number of open requests and a link, never who
  asked.

TLS to the relay (STARTTLS or ``SMTP_SSL``) verifies the certificate chain and
that it was issued for ``SMTP_HOST``. Log lines name the job or a count, never a
recipient.
"""

from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage

from app.config import settings
from app.logging_config import get_logger

log = get_logger("notifications")

_STATUS_DE = {
    "succeeded": "fertiggestellt",
    "failed": "fehlgeschlagen",
}


def _app_url(path: str) -> str:
    return f"{settings.app_public_url.rstrip('/')}{path}"


def _job_url(job_id: str) -> str:
    return _app_url(f"/jobs/{job_id}")


def _sender_note() -> str:
    return f"Diese E-Mail wurde automatisch von {settings.brand_name}" + (
        f" ({settings.brand_org})" if settings.brand_org else ""
    )


def build_message(to_email: str, *, job_id: str, filename: str | None, status: str) -> EmailMessage:
    status_de = _STATUS_DE.get(status, status)
    name = None
    if filename and settings.notify_include_filename:
        name = " ".join(filename.split())  # no line breaks in the subject header
    subject = f"Transkription {status_de}" + (f": {name}" if name else "")
    what = f"die Transkription von {name}" if name else "Ihre Transkription"
    body = (
        "Hallo,\n\n"
        f"{what} wurde {status_de}.\n\n"
        f"Ergebnis öffnen:\n{_job_url(job_id)}\n\n"
        + _sender_note()
        + " gesendet. Benachrichtigungen lassen sich in den Kontoeinstellungen abschalten.\n"
    )
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.smtp_from
    msg["To"] = to_email
    msg.set_content(body)
    return msg


def send_job_done_email(to_email: str, *, job_id: str, filename: str | None, status: str) -> None:
    if not settings.notifications_enabled or not to_email:
        return

    try:
        msg = build_message(to_email, job_id=job_id, filename=filename, status=status)
        _send([msg])
        log.info("notification_sent", job_id=job_id, status=status)
    except Exception as exc:  # noqa: BLE001 — never let notification break a job
        # Type only: SMTP errors can quote the recipient address.
        log.warning("notification_failed", job_id=job_id, error=type(exc).__name__)


# ---- Pilot mode: an account waits for approval ----------------------------------
def build_approval_request_message(to_email: str, *, pending: int) -> EmailMessage:
    """The mail to an admin. It names no person: the requests are in the user
    management, behind the admin's sign-in."""
    requests = "Eine Anfrage wartet" if pending == 1 else f"{pending} Anfragen warten"
    body = (
        "Hallo,\n\n"
        "im Pilotbetrieb hat sich ein neues Konto per Single Sign-on angemeldet und wartet "
        "auf die Freigabe.\n"
        f"{requests} auf eine Entscheidung.\n\n"
        f"Freigeben oder ablehnen:\n{_app_url('/admin?approval=pending')}\n\n"
        + _sender_note()
        + " an die Admins gesendet, weil der Pilotmodus eingeschaltet ist.\n"
    )
    msg = EmailMessage()
    msg["Subject"] = "Neues Konto wartet auf Freigabe"
    msg["From"] = settings.smtp_from
    msg["To"] = to_email
    msg.set_content(body)
    return msg


def send_approval_request_emails(recipients: list[str], *, pending: int) -> int:
    """One mail per admin over one SMTP connection; the number sent (0 on failure)."""
    if not settings.notifications_enabled or not recipients:
        return 0
    try:
        _send([build_approval_request_message(to, pending=pending) for to in recipients])
    except Exception as exc:  # noqa: BLE001 — never let a notification break a sign-in
        log.warning("approval_notification_failed", error=type(exc).__name__)
        return 0
    log.info("approval_notification_sent", recipients=len(recipients), pending=pending)
    return len(recipients)


def _send(messages: list[EmailMessage]) -> None:
    tls = _tls_context()
    if settings.smtp_ssl:
        with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=15, context=tls) as s:
            _login_and_send(s, messages)
    else:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as s:
            if settings.smtp_starttls:
                # Raises if the server does not offer STARTTLS: no plaintext fallback.
                s.starttls(context=tls)
            _login_and_send(s, messages)


def _tls_context() -> ssl.SSLContext:
    # smtplib's own default (context=None) is ssl._create_stdlib_context(), which checks
    # neither the certificate nor the hostname. This one requires a certificate chain to
    # a CA in the system store, matches it against SMTP_HOST and allows TLS 1.2+ only.
    return ssl.create_default_context()


def _login_and_send(server: smtplib.SMTP, messages: list[EmailMessage]) -> None:
    if settings.smtp_user:
        server.login(settings.smtp_user, settings.smtp_password)
    for msg in messages:
        server.send_message(msg)
