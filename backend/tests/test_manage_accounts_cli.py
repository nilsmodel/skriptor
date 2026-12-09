"""Management CLI, account commands (app/manage.py): create-admin on an account that
is already an admin and on a disabled one, the flags of list-users, approving a
disabled account, audit-ref with and without --list, unlock --ip, and the module
entry point."""

from __future__ import annotations

import argparse
import runpy
import sys
from datetime import UTC, datetime
from operator import itemgetter
from types import SimpleNamespace

import pytest
import redis
from sqlalchemy import select

from app import manage as manage_module
from app.audit import email_detail
from app.config import settings
from app.db import SyncSessionLocal
from app.manage import main as manage
from app.models import AppRole, ApprovalStatus, AuditEvent, IdentityProvider, User
from app.security.passwords import verify_password
from app.security.pseudonym import email_ref
from app.security.ratelimit import lockout_key

NEW_PHRASE = "promoted-phrase-2026"  # the password create-admin sets (a test value)


def _row(email: str) -> User:
    with SyncSessionLocal() as db:
        return db.execute(select(User).where(User.email == email)).scalar_one()


def _audit() -> list[tuple[str, object, dict | None]]:
    with SyncSessionLocal() as db:
        rows = db.execute(
            select(AuditEvent.event_type, AuditEvent.actor_user_id, AuditEvent.detail).order_by(
                AuditEvent.ts
            )
        ).all()
    return [tuple(r) for r in rows]


def test_create_admin_on_an_admin_only_resets_its_password(create_user, capsys):
    admin = create_user(role=AppRole.admin)
    assert manage(["create-admin", "--email", admin.email, "--password", NEW_PHRASE]) == 0
    out = capsys.readouterr().out
    assert f"Promoted existing user to admin: {admin.email}" in out
    assert "Temporary password" not in out
    row = _row(admin.email)
    assert (row.app_role, row.must_change_password) == (AppRole.admin, True)
    assert verify_password(NEW_PHRASE, row.password_hash)
    # No role change to record: only the new password is audited.
    assert _audit() == [("password_changed", None, {"target": admin.id_str, "via": "cli"})]


@pytest.mark.parametrize("approval", [ApprovalStatus.approved, ApprovalStatus.rejected])
def test_create_admin_enables_a_disabled_local_account(create_user, capsys, approval):
    # The way back in for an operator whose own account was disabled (or turned away).
    user = create_user(disabled=True, approval_status=approval)
    assert manage(["create-admin", "--email", user.email, "--password", NEW_PHRASE]) == 0
    assert f"Promoted existing user to admin: {user.email}" in capsys.readouterr().out
    row = _row(user.email)
    assert (row.app_role, row.disabled, row.approval_status, row.must_change_password) == (
        AppRole.admin,
        False,
        ApprovalStatus.approved,
        True,
    )
    assert verify_password(NEW_PHRASE, row.password_hash)
    # One audit row per change, all in the CLI's transaction (same timestamp).
    target = {"target": user.id_str, "via": "cli"}
    expected = [
        ("password_changed", None, target),
        ("role_changed", None, {**target, "role": "admin"}),
        ("user_disabled", None, {**target, "disabled": False}),
    ]
    if approval == ApprovalStatus.rejected:
        expected.append(("user_approved", None, target))
    assert sorted(_audit(), key=itemgetter(0)) == sorted(expected, key=itemgetter(0))


def test_list_users_prints_every_flag(create_user, capsys):
    create_user(email="plain@example.com")
    create_user(
        email="flagged@example.com",
        disabled=True,
        must_change_password=True,
        totp_enabled=True,
        deletion_requested_at=datetime.now(UTC),
        approval_status=ApprovalStatus.pending,
    )
    create_user(
        email="turned-away@example.com",
        provider=IdentityProvider.keycloak,
        password=None,
        disabled=True,
        approval_status=ApprovalStatus.rejected,
    )
    assert manage(["list-users"]) == 0
    rows = {line.split()[0]: line.split()[1:] for line in capsys.readouterr().out.splitlines()}
    assert rows == {
        "plain@example.com": ["user", "local"],
        "flagged@example.com": [
            "user",
            "local",
            "disabled",
            "must-change-pw",
            "2fa",
            "deletion-pending",
            "approval-pending",
        ],
        "turned-away@example.com": ["user", "keycloak", "disabled", "approval-rejected"],
    }


def test_approving_a_disabled_account_keeps_it_disabled_and_says_so(create_user, capsys):
    blocked = create_user(
        provider=IdentityProvider.keycloak,
        password=None,
        approval_status=ApprovalStatus.pending,
        disabled=True,
    )
    assert manage(["approve", "--email", blocked.email]) == 0
    out = capsys.readouterr().out
    assert f"Approved {blocked.email}" in out
    assert "Note: the account is disabled; enable it in the admin area" in out
    row = _row(blocked.email)
    assert (row.approval_status, row.disabled) == (ApprovalStatus.approved, True)

    enabled = create_user(
        provider=IdentityProvider.keycloak, password=None, approval_status=ApprovalStatus.pending
    )
    assert manage(["approve", "--email", enabled.email]) == 0
    assert "Note:" not in capsys.readouterr().out


def test_audit_ref_lists_the_rows_only_on_request(capsys):
    with SyncSessionLocal() as db:
        for reason in ("bad_password", "totp"):
            detail = {**email_detail("who@example.com"), "reason": reason}
            db.add(AuditEvent(event_type="login_failure", detail=detail))
        db.add(AuditEvent(event_type="login_failure", detail=email_detail("other@example.com")))
        db.commit()
    ref = email_ref("who@example.com")

    assert manage(["audit-ref", "--email", "who@example.com"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"email_ref: {ref}",
        "Audit rows with this reference: 2",
    ]

    assert manage(["audit-ref", "--email", "who@example.com", "--list"]) == 0
    listed = capsys.readouterr().out.splitlines()[2:]
    # One line per row (same timestamp here, so in no fixed order), without the reference.
    assert all("login_failure" in line and ref not in line for line in listed)
    assert sorted(line.split(" actor=- ip=- ", 1)[1] for line in listed) == [
        "{'reason': 'bad_password'}",
        "{'reason': 'totp'}",
    ]


def test_unlock_ip_resets_only_the_counters_of_that_address(capsys):
    r = redis.from_url(settings.redis_url(settings.redis_db_ratelimit), decode_responses=True)
    try:
        ip, other = "203.0.113.7", "198.51.100.9"
        own = [f"rl:login:min:{ip}", f"rl:login:hour:{ip}", f"rl:oidc:min:{ip}"]
        kept = [f"rl:login:min:{other}", f"rl:oidc:min:{other}", lockout_key("a@example.com")]
        for key in own + kept:
            r.set(key, 7)

        assert manage(["unlock", "--ip", ip]) == 0
        assert "Removed 3 lockout/rate-limit key(s)" in capsys.readouterr().out
        assert r.exists(*own) == 0
        assert r.exists(*kept) == len(kept)
    finally:
        r.close()


class _ParserWithAnUnhandledCommand(argparse.ArgumentParser):
    """The real parser of app.manage plus one command that main() has no branch for."""

    def add_subparsers(self, **kwargs):
        commands = super().add_subparsers(**kwargs)
        if kwargs.get("dest") == "cmd":
            commands.add_parser("no-such-command")
        return commands


def test_a_parsed_command_without_a_handler_fails(monkeypatch):
    # Defensive fallback of the dispatcher: argparse only lets known commands through,
    # but a command added to the parser without a branch must not report success.
    # Only app.manage sees the extended parser; argparse itself stays untouched.
    monkeypatch.setattr(
        manage_module, "argparse", SimpleNamespace(ArgumentParser=_ParserWithAnUnhandledCommand)
    )
    assert manage(["no-such-command"]) == 1


@pytest.mark.filterwarnings("ignore:'app.manage' found in sys.modules:RuntimeWarning")
def test_module_entry_point_exits_with_the_command_status(create_user, monkeypatch, capsys):
    create_user(email="listed@example.com")
    monkeypatch.setattr(sys, "argv", ["app.manage", "list-users"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("app.manage", run_name="__main__")
    assert exc.value.code == 0
    assert "listed@example.com" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["app.manage", "approve", "--email", "nobody@example.com"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("app.manage", run_name="__main__")
    assert exc.value.code == 1
    assert "No such user: nobody@example.com" in capsys.readouterr().err
