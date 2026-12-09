"""Pilot mode: admins let new SSO accounts in (T88).

While pilot mode is on (runtime settings row, switched in the admin area and
seeded from ``PILOT_MODE``), an SSO identity signing in for the first time
gets an account with ``approval_status = pending``. It can sign in, and
``/api/auth/me``, ``/api/auth/csrf`` and ``/api/auth/logout`` work, so the SPA
shows a waiting page; every other call with a session answers ``403``
``pending_approval`` (``approved_user`` in app/auth/deps.py). Admins decide in
the user management or with ``python -m app.manage approve --email …``:

- approve ("Freigeben"): the account is let in. A rejected account is enabled
  again; a pending one keeps its ``disabled`` flag (an admin may have disabled
  it on purpose);
- reject ("Ablehnen"): the account is disabled, its sessions end. It stays
  stored as a block, so the next SSO sign-in is refused instead of opening a
  new request; deleting it is a separate admin action.

An account being erased is neither approved nor rejected: it stays locked
until its erasure has finished (critique of T87: no way back for an account
whose deletion was requested).

Never pending: accounts that existed before pilot mode, accounts created while
it is off, local accounts (created by an admin, the bootstrap or the CLI) and
SSO accounts the identity provider makes app admins (``OIDC_ADMIN_ROLES``).
Without the last rule an SSO-only installation could lock out its own admins.
So an admin account is always approved.

When SMTP is configured, the admins get a mail about a new request (number of
open requests and a link, no names), at most one every
``APPROVAL_MAIL_INTERVAL_SECONDS``. Only a mail that went out starts that
interval: a request that finds no admin to mail or nobody waiting, or whose mail
fails, leaves the next request free to mail.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import notifications
from app.config import settings
from app.db import AsyncSessionLocal
from app.logging_config import get_logger
from app.models import AppRole, ApprovalStatus, User
from app.redis_client import ratelimit_redis

log = get_logger(__name__)

# Placeholder address of SSO accounts without a verified e-mail (provisioning).
_PLACEHOLDER_DOMAIN = "@sso.local"
# At most one mail to the admins per interval; the mail names the number of open
# requests, so later ones are not lost, only not announced separately.
APPROVAL_MAIL_INTERVAL_SECONDS = 600
_MAIL_THROTTLE_KEY = "pilot:approval-mail"
# Gives the interval back only while the key is still this attempt's, never a
# later attempt's (compare and delete in one server-side step).
_RELEASE_THROTTLE_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""

RefusalReason = Literal["deletion_pending", "not_pending"]


class ApprovalRefused(Exception):
    """The account cannot be approved or rejected (``reason``)."""

    def __init__(self, reason: RefusalReason) -> None:
        super().__init__(reason)
        self.reason: RefusalReason = reason


def initial_status(*, pilot_mode: bool, role: AppRole) -> ApprovalStatus:
    """Approval status of a NEW SSO account."""
    if pilot_mode and role != AppRole.admin:
        return ApprovalStatus.pending
    return ApprovalStatus.approved


def is_waiting(user: User) -> bool:
    """Counted as an open request: pending and not being erased."""
    return user.approval_status == ApprovalStatus.pending and user.deletion_requested_at is None


def approve(user: User) -> bool:
    """Let the account in; True if anything changed. The caller commits and audits."""
    if user.deletion_requested_at is not None:
        raise ApprovalRefused("deletion_pending")
    if user.approval_status == ApprovalStatus.approved:
        return False
    if user.approval_status == ApprovalStatus.rejected:
        user.disabled = False  # rejecting disabled it
    user.approval_status = ApprovalStatus.approved
    return True


def reject(user: User) -> bool:
    """Turn a waiting account away (= disable it); True if anything changed. The
    caller commits, audits and ends the account's sessions."""
    if user.deletion_requested_at is not None:
        raise ApprovalRefused("deletion_pending")
    if user.approval_status == ApprovalStatus.rejected:
        return False
    if user.approval_status != ApprovalStatus.pending:
        raise ApprovalRefused("not_pending")
    user.approval_status = ApprovalStatus.rejected
    user.disabled = True
    return True


_WAITING = (User.approval_status == ApprovalStatus.pending, User.deletion_requested_at.is_(None))


async def pending_count(db: AsyncSession) -> int:
    return (await db.execute(select(func.count()).select_from(User).where(*_WAITING))).scalar_one()


async def _admin_recipients(db: AsyncSession) -> list[str]:
    """Verified addresses of enabled admins (no ``…@sso.local`` placeholders)."""
    rows = await db.execute(
        select(User.email).where(
            User.app_role == AppRole.admin,
            User.disabled.is_(False),
            User.deletion_requested_at.is_(None),
            User.approval_status == ApprovalStatus.approved,
            User.email_verified.is_(True),
        )
    )
    return sorted(
        {email for email in rows.scalars() if not email.lower().endswith(_PLACEHOLDER_DOMAIN)}
    )


async def notify_admins_of_request() -> None:
    """Background task after a new account started waiting: mail the admins,
    if SMTP is configured and no such mail went out in the last interval. Never
    raises (the sign-in has already been answered)."""
    if not settings.notifications_enabled:
        return
    try:
        async with AsyncSessionLocal() as db:
            recipients = await _admin_recipients(db)
            waiting = await pending_count(db)
        if not recipients or waiting == 0:
            # Nothing to send, and the interval stays free: an admin who confirms
            # an address a minute later hears of the next request.
            return
        # Taken only now, right before sending. SET NX: of two requests at the same
        # moment only one mails; the other's account is in this count or the next.
        throttle = ratelimit_redis()
        token = uuid.uuid4().hex
        if not await throttle.set(
            _MAIL_THROTTLE_KEY, token, nx=True, ex=APPROVAL_MAIL_INTERVAL_SECONDS
        ):
            return
        sent = 0
        try:
            sent = await asyncio.to_thread(
                notifications.send_approval_request_emails, recipients, pending=waiting
            )
        finally:
            if not sent:
                # The mail did not go out (SMTP error, logged by the sender): the
                # next request may try again instead of waiting out the interval.
                await throttle.eval(_RELEASE_THROTTLE_LUA, 1, _MAIL_THROTTLE_KEY, token)
    except Exception as exc:  # noqa: BLE001 — best-effort, like every notification
        log.warning("approval_notification_skipped", error=type(exc).__name__)
