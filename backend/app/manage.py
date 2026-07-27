"""Management CLI (run inside the api container).

Usage:
  python -m app.manage create-admin --email you@example.com [--password ...]
  python -m app.manage list-users
"""

from __future__ import annotations

import argparse
import secrets
import sys

from sqlalchemy import func, select

from app.db import SyncSessionLocal
from app.models import AppRole, IdentityProvider, User
from app.security.passwords import hash_password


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
            existing.app_role = AppRole.admin
            existing.disabled = False
            if existing.identity_provider == IdentityProvider.local:
                existing.password_hash = hash_password(password)
                existing.must_change_password = True
            db.commit()
            print(f"Promoted existing user to admin: {email}")
        else:
            db.add(
                User(
                    email=email,
                    email_verified=True,
                    display_name="Administrator",
                    password_hash=hash_password(password),
                    identity_provider=IdentityProvider.local,
                    app_role=AppRole.admin,
                    must_change_password=True,
                )
            )
            db.commit()
            print(f"Created admin: {email}")

    if generated:
        print(f"Temporary password (change on first login): {password}")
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
            print(
                f"{u.email:40s} {u.app_role.value:6s} {u.identity_provider.value:9s} "
                f"{' '.join(flags)}"
            )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.manage")
    sub = parser.add_subparsers(dest="cmd", required=True)

    ca = sub.add_parser("create-admin", help="Create or promote a local admin")
    ca.add_argument("--email", required=True)
    ca.add_argument("--password", default=None, help="Omit to auto-generate a temporary one")

    sub.add_parser("list-users", help="List all users")

    args = parser.parse_args(argv)
    if args.cmd == "create-admin":
        return _create_admin(args.email, args.password)
    if args.cmd == "list-users":
        return _list_users()
    return 1


if __name__ == "__main__":
    sys.exit(main())
