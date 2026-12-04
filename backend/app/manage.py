"""Management CLI (run inside the api container).

Usage:
  python -m app.manage create-admin --email you@example.com [--password ...]
  python -m app.manage list-users
  python -m app.manage approve --email someone@example.com
  python -m app.manage unlock [--email you@example.com] [--ip 203.0.113.7] [--all]
  python -m app.manage reset-totp --email you@example.com
  python -m app.manage audit-ref --email someone@example.com [--list]
  python -m app.manage finish-erasures
  python -m app.manage retention preview
  python -m app.manage retention run [--dry-run] [--force-orphans]
  python -m app.manage erasure-journal export [--output FILE]
  python -m app.manage erasure-journal replay [--file FILE|-]... [--dry-run]
  python -m app.manage erasure-journal forget --id UUID
  python -m app.manage stuck-jobs [--fail]
"""

from __future__ import annotations

import argparse
import secrets
import sys
from datetime import UTC, datetime

from sqlalchemy import func, select

from app.audit import (
    PASSWORD_CHANGED,
    ROLE_CHANGED,
    TOTP_DISABLED,
    USER_APPROVED,
    USER_CREATED,
    USER_DISABLED,
    audit_row,
)
from app.auth import approval
from app.db import SyncSessionLocal
from app.models import AppRole, ApprovalStatus, AuditEvent, IdentityProvider, Job, JobStatus, User
from app.security.passwords import hash_password

# Shown to the job owner in the UI (fixed German text, like the worker's errors).
_ERR_WORKER_LOST = "Worker nicht mehr erreichbar, Verarbeitung abgebrochen. Bitte erneut starten."


def _create_admin(email: str, password: str | None) -> int:
    email = email.strip().lower()
    generated = password is None
    if generated:
        password = secrets.token_urlsafe(15)

    with SyncSessionLocal() as db:
        existing = db.execute(
            select(User).where(func.lower(User.email) == email)
        ).scalar_one_or_none()

        if existing:
            if existing.deletion_requested_at is not None:
                # Promoting it would enable it again while its erasure goes on.
                print(
                    f"Refusing: {email} is being deleted. Use another e-mail.",
                    file=sys.stderr,
                )
                return 1
            if existing.identity_provider != IdentityProvider.local:
                # SSO roles come from the IdP on every login (provisioning) and the
                # stored address may be an IdP claim - never promote such an account.
                print(
                    f"Refusing: {email} is an SSO account ({existing.identity_provider.value}). "
                    "Grant the admin role in the identity provider or use another e-mail.",
                    file=sys.stderr,
                )
                return 1
            target = str(existing.id)
            # Same transaction as the changes: no CLI change without its audit row
            # (like reset-totp, without a log line: the CLI prints its own output).
            events: list[tuple[str, dict]] = []
            if existing.app_role != AppRole.admin:
                events.append((ROLE_CHANGED, {"target": target, "role": "admin", "via": "cli"}))
            if existing.disabled:
                events.append((USER_DISABLED, {"target": target, "disabled": False, "via": "cli"}))
            # An admin account is always approved (app/auth/approval.py).
            if existing.approval_status != ApprovalStatus.approved:
                events.append((USER_APPROVED, {"target": target, "via": "cli"}))
            events.append((PASSWORD_CHANGED, {"target": target, "via": "cli"}))
            existing.app_role = AppRole.admin
            existing.disabled = False
            existing.approval_status = ApprovalStatus.approved
            existing.password_hash = hash_password(password)
            existing.must_change_password = True
            for event_type, detail in events:
                db.add(audit_row(event_type=event_type, detail=detail))
            db.commit()
            print(f"Promoted existing user to admin: {email}")
        else:
            user = User(
                email=email,
                email_verified=True,
                display_name="Administrator",
                password_hash=hash_password(password),
                identity_provider=IdentityProvider.local,
                app_role=AppRole.admin,
                must_change_password=True,
            )
            db.add(user)
            db.flush()  # the id, for the audit row of the same transaction
            detail = {"target": str(user.id), "via": "cli", "role": AppRole.admin.value}
            db.add(audit_row(event_type=USER_CREATED, detail=detail))
            db.commit()
            print(f"Created admin: {email}")

    if generated:
        print(f"Temporary password (change on first login): {password}")

    from app.config import settings

    if not settings.local_login_active:
        print(
            "Note: local login is switched off (LOCAL_LOGIN_ENABLED=false). This admin can "
            "sign in only after setting LOCAL_LOGIN_ENABLED=true and restarting the api."
        )
    return 0


def _list_users() -> int:
    with SyncSessionLocal() as db:
        users = db.execute(select(User).order_by(User.created_at)).scalars().all()
        for u in users:
            flags = []
            if u.disabled:
                flags.append("disabled")
            if u.must_change_password:
                flags.append("must-change-pw")
            if u.totp_enabled:
                flags.append("2fa")
            if u.deletion_requested_at is not None:
                flags.append("deletion-pending")
            if u.approval_status != ApprovalStatus.approved:
                flags.append(f"approval-{u.approval_status.value}")
            print(
                f"{u.email:40s} {u.app_role.value:6s} {u.identity_provider.value:9s} "
                f"{' '.join(flags)}"
            )
    return 0


def _approve(email: str) -> int:
    """Pilot mode: let a waiting (or rejected) account in, like "Freigeben" in the
    admin area. Never an account that is being erased."""
    email = email.strip().lower()
    with SyncSessionLocal() as db:
        user = db.execute(
            select(User).where(func.lower(User.email) == email).with_for_update()
        ).scalar_one_or_none()
        if user is None:
            print(f"No such user: {email}", file=sys.stderr)
            return 1
        try:
            changed = approval.approve(user)
        except approval.ApprovalRefused:
            print(
                f"Refusing: {email} is being deleted; it stays locked until then.",
                file=sys.stderr,
            )
            return 1
        if not changed:
            print(f"{email} is already approved; nothing to do")
            return 0
        # Same transaction as the change: no approval without its audit row.
        db.add(audit_row(event_type=USER_APPROVED, detail={"target": str(user.id), "via": "cli"}))
        db.commit()
        still_disabled = user.disabled
    print(f"Approved {email}")
    if still_disabled:
        print("Note: the account is disabled; enable it in the admin area to let it sign in.")
    return 0


def _unlock(email: str | None, ip: str | None, everything: bool) -> int:
    import redis

    from app.config import settings
    from app.security.ratelimit import unlock_counters

    r = redis.from_url(settings.redis_url(settings.redis_db_ratelimit), decode_responses=True)
    try:
        removed = unlock_counters(r, email=email, ip=ip, everything=everything)
    finally:
        r.close()
    print(f"Removed {removed} lockout/rate-limit key(s)")
    return 0


def _reset_totp(email: str) -> int:
    """Lost authenticator: switch 2FA off so the user signs in with the password alone
    and can enrol again on the account page. SSO accounts manage 2FA in the IdP."""
    email = email.strip().lower()
    with SyncSessionLocal() as db:
        user = db.execute(select(User).where(func.lower(User.email) == email)).scalar_one_or_none()
        if user is None:
            print(f"No such user: {email}", file=sys.stderr)
            return 1
        if user.identity_provider != IdentityProvider.local:
            print(
                f"Refusing: {email} is an SSO account ({user.identity_provider.value}). "
                "Its 2FA is managed in the identity provider.",
                file=sys.stderr,
            )
            return 1
        if not user.totp_enabled:
            print(f"2FA is not enabled for {email}; nothing to reset")
            return 0
        user.totp_enabled = False
        user.totp_secret_enc = None
        user.totp_setup_at = None
        # Same transaction as the change: no reset without its audit row.
        db.add(AuditEvent(event_type=TOTP_DISABLED, detail={"target": str(user.id), "via": "cli"}))
        db.commit()
    print(f"2FA switched off for {email}; the user can now sign in with the password alone")
    return 0


def _audit_ref(email: str, show: bool) -> int:
    """The pseudonymous reference under which the audit log (and the login
    lockout) keeps an e-mail address, for an investigation; ``--list`` also
    prints the audit rows that carry it. Needs the deployment's app_secret_key:
    references computed under another key do not match."""
    from app.security.pseudonym import email_ref

    ref = email_ref(email)
    print(f"email_ref: {ref}")
    with SyncSessionLocal() as db:
        rows = (
            db.execute(
                select(AuditEvent)
                .where(AuditEvent.detail["email_ref"].astext == ref)
                .order_by(AuditEvent.ts)
            )
            .scalars()
            .all()
        )
        print(f"Audit rows with this reference: {len(rows)}")
        if show:
            for row in rows:
                detail = {k: v for k, v in (row.detail or {}).items() if k != "email_ref"}
                print(
                    f"  {row.ts.isoformat()}  {row.event_type:24s} "
                    f"actor={row.actor_user_id or '-'} ip={row.source_ip or '-'} {detail}"
                )
    return 0


def _finish_erasures() -> int:
    """Finish pending account erasures now (normally the worker or the maintenance
    service does it): those whose jobs have ended, or run past the time limit."""
    from app.privacy.erasure import finish_pending_erasures

    counts = finish_pending_erasures(limit=1000)
    print(f"Erasures finished: {counts['finished']}, still pending: {counts['pending']}")
    return 0


def _print_counts(counts: dict) -> None:
    preview = set(counts.get("preview", []))
    for key, value in counts.items():
        if key in ("preview", "changed", "incomplete"):
            continue
        if isinstance(value, dict):
            value = ", ".join(f"{k}={v}" for k, v in sorted(value.items())) or "-"
        note = "  (would be)" if key in preview else ""
        print(f"  {key:24s} {value}{note}")


def _retention_preview() -> int:
    """What a run would delete under the configured policy if retention were active
    (database counts; objects without a job show up in a run's orphan counts)."""
    from app.db import SyncSessionLocal as Session
    from app.privacy.retention import preview
    from app.runtime_settings import effective_retention, get_row_sync

    with Session() as db:
        eff = effective_retention(get_row_sync(db))
    print(
        f"Retention mode: {eff.mode}"
        + (" (preview required: an admin has to activate it)" if eff.preview_required else "")
        + (" [locked to the environment]" if eff.locked else "")
    )
    print("A run with the configured periods, if active, would:")
    _print_counts(preview(eff.policy))
    return 0


def _retention_run(dry_run: bool, force_orphans: bool = False) -> int:
    """One retention run now, with the effective mode (``--dry-run``: count only,
    change nothing). Shares the lock with the maintenance service.
    ``--force-orphans``: also delete objects without a job that a run holds back
    because the database looks empty or there are suspiciously many; only once
    the database is known to be the right one."""
    from app.privacy.retention import run_retention

    result = run_retention(trigger="cli", dry_run=dry_run, force_orphans=force_orphans)
    if result is None:
        print("Another retention run is in progress; try again later.", file=sys.stderr)
        return 1
    print(
        f"Retention run ({result.mode}): {result.counts['changed']} changed or deleted, "
        f"{result.errors} error(s)"
    )
    _print_counts(result.counts)
    if result.error_summary:
        print(f"Errors: {result.error_summary}")
    if result.incomplete:
        print("Stopped at the time budget; the next run continues.")
    return 0 if result.errors == 0 else 1


def _journal_export(output: str | None) -> int:
    """The erasure journal (UUIDs of deleted accounts and jobs) as JSON lines:
    take it before restoring a dump, replay it afterwards."""
    from app.privacy import journal

    entries = journal.export_entries()
    if output in (None, "-"):
        sys.stdout.writelines(journal.iter_lines(entries))
        sys.stdout.flush()
    else:
        with open(output, "w", encoding="utf-8") as f:
            f.writelines(journal.iter_lines(entries))
    print(f"Exported {len(entries)} erasure journal entries", file=sys.stderr)
    return 0


def _journal_replay(files: list[str], dry_run: bool) -> int:
    """After restoring a dump: merge the journal file of the maintenance service
    and the given exports into the table, then delete again every journaled
    account and job that exists (they came back with the backup)."""
    import pathlib

    from app.privacy import journal

    sources: list[tuple[str, list[journal.Entry], bool]] = []
    own = journal.journal_file()
    if own is not None and own.exists():
        entries, bad = journal.read_entries(own)
        sources.append((str(own), entries, True))
        if bad:
            print(f"{own}: skipped {bad} unreadable line(s)", file=sys.stderr)
    elif own is not None:
        print(f"No journal file at {own}", file=sys.stderr)
    for name in files:
        if name == "-":
            entries, bad = journal.read_entries(sys.stdin)
        else:
            path = pathlib.Path(name)
            if not path.is_file():
                print(f"No such file: {name}", file=sys.stderr)
                return 1
            entries, bad = journal.read_entries(path)
        sources.append((name, entries, False))
        if bad:
            print(f"{name}: skipped {bad} unreadable line(s)", file=sys.stderr)
    if own is None and not files:
        print(
            "Note: ERASURE_JOURNAL_DIR is not set here; only the database's own entries count. "
            "Run this in the maintenance container or pass --file.",
            file=sys.stderr,
        )

    if dry_run:
        entries = journal.export_entries() + [e for _, found, _ in sources for e in found]
        users, jobs = journal.resurrected(entries)
        print(f"Would delete again: {len(users)} account(s), {len(jobs)} job(s)")
        return 0

    for name, entries, mirrored in sources:
        added = journal.merge(entries, mirrored=mirrored)
        print(f"{name}: {len(entries)} entries, {added} new to the database")
    result = journal.replay()
    print(
        f"Found again: {result.accounts} account(s), {result.jobs} job(s). "
        f"Erased {result.accounts_erased} account(s) ({result.accounts_pending} pending), "
        f"deleted {result.jobs_deleted} job(s), {result.failed} failure(s)."
    )
    for problem in result.problems:
        print(f"  {problem}", file=sys.stderr)
    if result.accounts_pending:
        print(
            "Pending erasures wait for a running job; the maintenance service finishes them "
            "(or: python -m app.manage finish-erasures)."
        )
    return 0 if result.complete else 1


def _journal_forget(subject: str) -> int:
    """Take one account or job out of the erasure journal (a dump restored to undo
    its deletion), so no replay deletes it again."""
    import uuid

    from app.privacy import journal

    try:
        subject_id = uuid.UUID(subject)
    except ValueError:
        print(f"Not a UUID: {subject}", file=sys.stderr)
        return 1
    rows, lines = journal.forget(subject_id)
    print(f"Removed {rows} journal row(s) and {lines} file line(s) for {subject_id}")
    return 0


def _stuck_jobs(fail: bool) -> int:
    """List running jobs whose worker is gone (nobody holds the run lease); exit 1 if
    there are any. --fail marks them failed so their owners can start them again; a
    late broker redelivery of such a job then finds it terminal and skips it."""
    import redis

    from app.config import settings
    from app.transcription.lease import LEASE_TTL, lease_key, stuck_job_ids

    r = redis.from_url(settings.redis_url(settings.redis_db_pubsub), decode_responses=True)
    try:
        with SyncSessionLocal() as db:
            running = (
                db.execute(
                    select(Job).where(Job.status == JobStatus.running).order_by(Job.started_at)
                )
                .scalars()
                .all()
            )
            stuck = set(stuck_job_ids(r, [str(j.id) for j in running]))
            # A job that finished between both reads has released its lease: re-read it.
            db.expire_all()
            jobs = [j for j in running if str(j.id) in stuck and j.status == JobStatus.running]
            for job in jobs:
                started = job.started_at.isoformat(timespec="minutes") if job.started_at else "-"
                print(f"{job.id}  started {started}  stage={job.stage}  progress={job.progress}%")
            if not fail:
                hint = "; mark them failed with --fail" if jobs else ""
                print(f"{len(jobs)} stuck job(s){hint}")
                return 1 if jobs else 0
            marked = 0
            for job in jobs:
                # Hold the lease while deciding, so no worker can take the job meanwhile.
                lock = r.lock(lease_key(str(job.id)), timeout=LEASE_TTL)
                if not lock.acquire(blocking=False):
                    continue  # a worker has just picked it up
                try:
                    db.refresh(job)
                    if job.status != JobStatus.running:
                        continue
                    job.status = JobStatus.failed
                    job.stage = "failed"
                    job.error = _ERR_WORKER_LOST
                    job.finished_at = datetime.now(UTC)
                    db.commit()
                    marked += 1
                finally:
                    lock.release()
            print(f"Marked {marked} stuck job(s) failed")
    finally:
        r.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.manage")
    sub = parser.add_subparsers(dest="cmd", required=True)

    ca = sub.add_parser("create-admin", help="Create or promote a local admin")
    ca.add_argument("--email", required=True)
    ca.add_argument("--password", default=None, help="Omit to auto-generate a temporary one")

    sub.add_parser("list-users", help="List all users")

    ap = sub.add_parser("approve", help="Pilot mode: approve an account waiting for approval")
    ap.add_argument("--email", required=True)

    ul = sub.add_parser("unlock", help="Clear login lockout / per-IP rate-limit counters")
    ul.add_argument("--email", default=None, help="Lift the per-account lockout")
    ul.add_argument("--ip", default=None, help="Reset the per-IP login/OIDC counters")
    ul.add_argument("--all", action="store_true", dest="everything", help="Reset ALL counters")

    rt = sub.add_parser("reset-totp", help="Switch off 2FA for a local user (lost authenticator)")
    rt.add_argument("--email", required=True)

    ar = sub.add_parser(
        "audit-ref", help="Reference under which the audit log keeps an e-mail address"
    )
    ar.add_argument("--email", required=True)
    ar.add_argument("--list", action="store_true", dest="show", help="Print the matching rows")

    sub.add_parser("finish-erasures", help="Finish pending account erasures now")

    rp = sub.add_parser("retention", help="Retention: preview or run now")
    rsub = rp.add_subparsers(dest="retention_cmd", required=True)
    rsub.add_parser("preview", help="Count what a run would delete (configured periods)")
    rr = rsub.add_parser("run", help="Run retention now (same lock as the maintenance service)")
    rr.add_argument("--dry-run", action="store_true", help="Count only; delete and change nothing")
    rr.add_argument(
        "--force-orphans",
        action="store_true",
        help="Also delete objects without a job that runs held back (only with the right database)",
    )

    ej = sub.add_parser(
        "erasure-journal", help="Deleted accounts/jobs: export before, replay after a restore"
    )
    ejsub = ej.add_subparsers(dest="journal_cmd", required=True)
    ex = ejsub.add_parser("export", help="Write the journal as JSON lines (stdout by default)")
    ex.add_argument("--output", default=None, help="File to write; '-' or omitted = stdout")
    rpl = ejsub.add_parser(
        "replay", help="Delete again what the journal lists and a restore brought back"
    )
    rpl.add_argument(
        "--file",
        action="append",
        default=[],
        help="An export or a copy of the journal file ('-' = stdin); repeatable",
    )
    rpl.add_argument("--dry-run", action="store_true", help="Only count what would be deleted")
    fg = ejsub.add_parser(
        "forget", help="Remove one account/job from the journal (restore that undoes a deletion)"
    )
    fg.add_argument("--id", required=True, dest="subject", help="UUID of the account or job")

    sj = sub.add_parser("stuck-jobs", help="List running jobs whose worker is gone (exit 1 if any)")
    sj.add_argument("--fail", action="store_true", help="Mark them failed (owners can restart)")

    args = parser.parse_args(argv)
    if args.cmd == "create-admin":
        return _create_admin(args.email, args.password)
    if args.cmd == "list-users":
        return _list_users()
    if args.cmd == "approve":
        return _approve(args.email)
    if args.cmd == "unlock":
        if not (args.email or args.ip or args.everything):
            ul.error("give --email, --ip and/or --all")
        return _unlock(args.email, args.ip, args.everything)
    if args.cmd == "reset-totp":
        return _reset_totp(args.email)
    if args.cmd == "audit-ref":
        return _audit_ref(args.email, args.show)
    if args.cmd == "finish-erasures":
        return _finish_erasures()
    if args.cmd == "erasure-journal":
        if args.journal_cmd == "export":
            return _journal_export(args.output)
        if args.journal_cmd == "forget":
            return _journal_forget(args.subject)
        return _journal_replay(args.file, args.dry_run)
    if args.cmd == "retention":
        if args.retention_cmd == "preview":
            return _retention_preview()
        return _retention_run(args.dry_run, args.force_orphans)
    if args.cmd == "stuck-jobs":
        return _stuck_jobs(args.fail)
    return 1


if __name__ == "__main__":
    sys.exit(main())
