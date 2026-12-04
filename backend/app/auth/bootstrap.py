"""First-run admin bootstrap.

Creates the initial local admin ONLY when the users table is empty and both
``BOOTSTRAP_ADMIN_EMAIL`` and the ``bootstrap_admin_password`` secret are set.
The account is forced to change its password on first login. Once any user
exists, this path is a no-op. In SSO-only operation (LOCAL_LOGIN_ENABLED=false)
the account is still created, but it can sign in only after local login is
switched on again.
"""

from __future__ import annotations

from app.audit import USER_CREATED, audit_row, log_audit
from app.auth.service import count_users, normalize_email
from app.config import settings
from app.db import AsyncSessionLocal
from app.logging_config import get_logger
from app.models import AppRole, IdentityProvider, User
from app.security.passwords import hash_password

log = get_logger(__name__)


async def bootstrap_admin() -> None:
    email = settings.bootstrap_admin_email.strip()
    password = settings.bootstrap_admin_password.strip()
    if not email or not password:
        return

    async with AsyncSessionLocal() as db:
        if await count_users(db) > 0:
            return

        user = User(
            email=normalize_email(email),
            email_verified=True,
            display_name="Administrator",
            password_hash=hash_password(password),
            identity_provider=IdentityProvider.local,
            app_role=AppRole.admin,
            must_change_password=True,
        )
        db.add(user)
        await db.flush()  # the id, for the audit row of the same transaction
        detail = {"target": str(user.id), "via": "bootstrap", "role": AppRole.admin.value}
        db.add(audit_row(event_type=USER_CREATED, detail=detail))
        await db.commit()
        log_audit(USER_CREATED, detail=detail)
        # The address is in the environment already; the log gets the account id.
        log.info("bootstrap_admin_created", user_id=str(user.id))
        if not settings.local_login_active:
            log.warning("bootstrap_admin_cannot_sign_in", reason="local_login_disabled")
