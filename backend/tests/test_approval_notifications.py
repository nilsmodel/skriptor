"""Pilot mode, the admins' mail about waiting accounts (app/auth/approval.py): no
mail while nobody can receive it or nobody waits, only verified admins able to sign
in receive it, at most one mail per interval, and only a mail that went out starts
that interval; a broken Redis or database is logged and never raised into the
sign-in, and which accounts count as waiting."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
import redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import update
from sqlalchemy.exc import OperationalError

from app import notifications
from app.auth import approval
from app.config import settings
from app.db import SyncSessionLocal
from app.models import AppRole, ApprovalStatus, IdentityProvider, User


class _Log:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def warning(self, event: str, **kw) -> None:
        self.events.append(("warning", event, kw))


@pytest.fixture
def mails(monkeypatch) -> list[tuple[list[str], int]]:
    """SMTP configured; records the admin mails instead of sending them."""
    sent: list[tuple[list[str], int]] = []

    def _record(recipients: list[str], *, pending: int) -> int:
        sent.append((sorted(recipients), pending))
        return len(recipients)

    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from", "skriptor@example.com")
    monkeypatch.setattr(notifications, "send_approval_request_emails", _record)
    return sent


@pytest.fixture
def log(monkeypatch) -> _Log:
    rec = _Log()
    monkeypatch.setattr(approval, "log", rec)
    return rec


def _waiting(create_user, email: str = "waiting@example.com"):
    return create_user(
        email=email,
        provider=IdentityProvider.keycloak,
        password=None,
        approval_status=ApprovalStatus.pending,
    )


def _ratelimit_db() -> redis.Redis:
    return redis.from_url(settings.redis_url(settings.redis_db_ratelimit), decode_responses=True)


def _interval_running() -> bool:
    """A mail went out within the interval: the next request is not announced."""
    return _ratelimit_db().exists(approval._MAIL_THROTTLE_KEY) == 1


# `client` is requested only for its teardown (disposes this loop's engine and pools).
@pytest.mark.asyncio
async def test_no_mail_while_no_admin_can_receive_it(client, create_user, mails, log):
    _waiting(create_user)
    # An admin without a usable address (SSO placeholder) is no recipient.
    create_user(
        email="sub-1@sso.local",
        role=AppRole.admin,
        provider=IdentityProvider.keycloak,
        password=None,
    )
    await approval.notify_admins_of_request()
    assert mails == [] and log.events == []
    assert not _interval_running()


@pytest.mark.asyncio
async def test_admin_who_confirms_an_address_later_hears_of_the_next_request(
    client, create_user, mails, log
):
    _waiting(create_user, "one@example.com")
    admin = create_user(
        email="sub-1@sso.local",
        role=AppRole.admin,
        provider=IdentityProvider.keycloak,
        password=None,
    )
    await approval.notify_admins_of_request()  # nobody to tell yet
    # Minutes later the identity provider confirms the admin's address at sign-in,
    # and the next account starts waiting: that request must not be swallowed by
    # an interval no mail ever started.
    with SyncSessionLocal() as db:
        db.execute(update(User).where(User.id == admin.id).values(email="admin@example.com"))
        db.commit()
    _waiting(create_user, "two@example.com")
    await approval.notify_admins_of_request()
    assert mails == [(["admin@example.com"], 2)]
    assert log.events == []


@pytest.mark.asyncio
async def test_no_mail_while_nobody_waits(client, create_user, mails, log):
    create_user(email="admin@example.com", role=AppRole.admin)
    # An account being erased is no open request.
    create_user(
        email="leaving@example.com",
        provider=IdentityProvider.keycloak,
        password=None,
        approval_status=ApprovalStatus.pending,
        deletion_requested_at=datetime.now(UTC),
    )
    await approval.notify_admins_of_request()
    assert mails == [] and log.events == []

    # The interval did not start: the next account to wait is announced.
    assert not _interval_running()
    _waiting(create_user)
    await approval.notify_admins_of_request()
    assert mails == [(["admin@example.com"], 1)]


@pytest.mark.asyncio
async def test_mail_names_the_number_of_waiting_accounts(client, create_user, mails, log):
    create_user(email="admin@example.com", role=AppRole.admin)
    _waiting(create_user, "one@example.com")
    _waiting(create_user, "two@example.com")
    await approval.notify_admins_of_request()
    assert mails == [(["admin@example.com"], 2)]


@pytest.mark.asyncio
async def test_at_most_one_mail_per_interval(client, create_user, mails, log):
    create_user(email="admin@example.com", role=AppRole.admin)
    _waiting(create_user, "one@example.com")
    await approval.notify_admins_of_request()
    _waiting(create_user, "two@example.com")
    await approval.notify_admins_of_request()  # counted in the next mail, not announced
    assert mails == [(["admin@example.com"], 1)]
    ttl = _ratelimit_db().ttl(approval._MAIL_THROTTLE_KEY)
    assert 0 < ttl <= approval.APPROVAL_MAIL_INTERVAL_SECONDS


@pytest.mark.asyncio
async def test_requests_at_the_same_moment_send_one_mail(client, create_user, mails, log):
    create_user(email="admin@example.com", role=AppRole.admin)
    _waiting(create_user, "one@example.com")
    _waiting(create_user, "two@example.com")
    # Both background tasks find an admin and two waiting accounts; only one mails.
    await asyncio.gather(approval.notify_admins_of_request(), approval.notify_admins_of_request())
    assert mails == [(["admin@example.com"], 2)]
    assert log.events == []


@pytest.mark.asyncio
async def test_a_failed_mail_leaves_the_interval_free(client, create_user, mails, log, monkeypatch):
    create_user(email="admin@example.com", role=AppRole.admin)
    _waiting(create_user, "one@example.com")
    record = notifications.send_approval_request_emails  # the fixture's recorder
    attempts: list[int] = []

    def _relay_down_once(recipients: list[str], *, pending: int) -> int:
        attempts.append(pending)
        if len(attempts) == 1:
            return 0  # e.g. the relay refused the connection (the sender logs it)
        return record(recipients, pending=pending)

    monkeypatch.setattr(notifications, "send_approval_request_emails", _relay_down_once)
    await approval.notify_admins_of_request()
    assert mails == [] and not _interval_running()

    # The next request tries again instead of waiting out the interval.
    _waiting(create_user, "two@example.com")
    await approval.notify_admins_of_request()
    assert attempts == [1, 2]
    assert mails == [(["admin@example.com"], 2)]
    assert _interval_running()


@pytest.mark.asyncio
async def test_an_error_while_sending_is_logged_and_leaves_the_interval_free(
    client, create_user, mails, log, monkeypatch
):
    create_user(email="admin@example.com", role=AppRole.admin)
    _waiting(create_user)

    def _broken(recipients: list[str], *, pending: int) -> int:
        raise RuntimeError("no thread to send from")

    monkeypatch.setattr(notifications, "send_approval_request_emails", _broken)
    await approval.notify_admins_of_request()  # returns normally: the sign-in is answered
    assert log.events == [("warning", "approval_notification_skipped", {"error": "RuntimeError"})]
    assert not _interval_running()


@pytest.mark.asyncio
async def test_a_failed_mail_never_ends_another_attempts_interval(
    client, create_user, mails, log, monkeypatch
):
    create_user(email="admin@example.com", role=AppRole.admin)
    _waiting(create_user)

    def _slow_failure(recipients: list[str], *, pending: int) -> int:
        # The send hangs past the interval; meanwhile another attempt took the key
        # and mailed. Freeing it now would let a third request mail at once.
        _ratelimit_db().set(approval._MAIL_THROTTLE_KEY, "another-attempt", ex=600)
        return 0

    monkeypatch.setattr(notifications, "send_approval_request_emails", _slow_failure)
    await approval.notify_admins_of_request()
    assert _ratelimit_db().get(approval._MAIL_THROTTLE_KEY) == "another-attempt"


@pytest.mark.asyncio
async def test_mail_goes_only_to_verified_admins_who_can_sign_in(client, create_user, mails, log):
    create_user(email="admin@example.com", role=AppRole.admin)
    _waiting(create_user)
    # An SSO admin whose stored address is no longer the one the IdP confirms (the
    # new one belonged to another account): mail may go to a verified address only.
    unverified = create_user(
        email="old-address@example.com",
        role=AppRole.admin,
        provider=IdentityProvider.keycloak,
        password=None,
    )
    with SyncSessionLocal() as db:
        db.execute(update(User).where(User.id == unverified.id).values(email_verified=False))
        db.commit()
    create_user(email="disabled@example.com", role=AppRole.admin, disabled=True)
    # The next two rows are never written by the app itself (an erasure disables the
    # account, an admin is always approved), but a row edited by hand must not
    # receive the mail either.
    create_user(
        email="leaving@example.com", role=AppRole.admin, deletion_requested_at=datetime.now(UTC)
    )
    create_user(
        email="rejected@example.com", role=AppRole.admin, approval_status=ApprovalStatus.rejected
    )

    await approval.notify_admins_of_request()
    assert mails == [(["admin@example.com"], 1)]
    assert log.events == []


@pytest.mark.asyncio
async def test_unreachable_database_is_logged_not_raised(
    client, create_user, mails, log, monkeypatch
):
    create_user(email="admin@example.com", role=AppRole.admin)
    _waiting(create_user)

    class _DownDatabase:
        async def __aenter__(self):
            raise OperationalError("SELECT", {}, ConnectionRefusedError("connection refused"))

        async def __aexit__(self, *exc_info) -> bool:
            return False

    monkeypatch.setattr(approval, "AsyncSessionLocal", _DownDatabase)
    await approval.notify_admins_of_request()  # returns normally: the sign-in is answered
    assert mails == []
    assert log.events == [
        ("warning", "approval_notification_skipped", {"error": "OperationalError"})
    ]


@pytest.mark.asyncio
async def test_unreachable_redis_is_logged_not_raised(client, create_user, mails, log, monkeypatch):
    create_user(email="admin@example.com", role=AppRole.admin)
    _waiting(create_user)

    class _DownRedis:
        async def set(self, *args, **kwargs):
            raise RedisConnectionError("connection refused")

    monkeypatch.setattr(approval, "ratelimit_redis", lambda: _DownRedis())
    await approval.notify_admins_of_request()  # returns normally: the sign-in is answered
    assert mails == []
    assert log.events == [
        ("warning", "approval_notification_skipped", {"error": "ConnectionError"})
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("status", "erasing", "waiting"),
    [
        (ApprovalStatus.pending, False, True),
        (ApprovalStatus.pending, True, False),
        (ApprovalStatus.approved, False, False),
        (ApprovalStatus.rejected, False, False),
    ],
)
def test_only_pending_accounts_not_being_erased_are_waiting(status, erasing, waiting):
    user = User(
        email="someone@example.com",
        identity_provider=IdentityProvider.keycloak,
        app_role=AppRole.user,
        approval_status=status,
        deletion_requested_at=datetime.now(UTC) if erasing else None,
    )
    assert approval.is_waiting(user) is waiting
