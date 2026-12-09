"""get_sync_db, the sync twin of get_db: one session per unit of work; what a failing
caller left unfinished is rolled back and the error reaches the caller."""

from __future__ import annotations

import pytest
from sqlalchemy import event, inspect, select

from app.db import SyncSessionLocal, get_sync_db
from app.models import AppRole, IdentityProvider, User


def _emails() -> set[str]:
    with SyncSessionLocal() as db:
        return set(db.execute(select(User.email)).scalars())


def _account(email: str) -> User:
    return User(
        email=email,
        email_verified=True,
        display_name="Sync",
        password_hash=None,
        identity_provider=IdentityProvider.local,
        app_role=AppRole.user,
    )


def test_a_committed_unit_of_work_is_kept_and_the_session_closed():
    dependency = get_sync_db()
    db = next(dependency)
    account = _account("kept@example.com")
    db.add(account)
    db.commit()
    assert inspect(account).persistent  # still tracked while the caller works
    dependency.close()  # the caller is done

    assert _emails() == {"kept@example.com"}
    assert not db.in_transaction()
    # Closed: the session let go of what it tracked (the reference above keeps the
    # object alive, so this is not the garbage collector emptying the identity map).
    assert inspect(account).detached
    assert account not in db


def test_a_failing_caller_is_rolled_back_and_the_error_propagates():
    dependency = get_sync_db()
    db = next(dependency)
    rollbacks: list[object] = []
    event.listen(db, "after_rollback", rollbacks.append)
    db.add(_account("half-done@example.com"))
    db.flush()  # sent to the database, not committed

    with pytest.raises(RuntimeError, match="storage unreachable"):
        dependency.throw(RuntimeError("storage unreachable"))

    assert rollbacks == [db]
    assert not db.in_transaction()
    assert _emails() == set()
