"""SQL errors must not carry their bound parameters into the logs.

A logged traceback holds the exception text, and SQLAlchemy renders the bound
parameters into it unless the engine hides them: e-mail addresses (login, the
pseudonymisation of an erased account), filenames (a new job)."""

from __future__ import annotations

import pytest
from sqlalchemy import exc, text

from app import db


@pytest.mark.unit
def test_both_engines_hide_parameters():
    assert db.sync_engine.hide_parameters is True
    assert db.async_engine.sync_engine.hide_parameters is True


@pytest.mark.unit
def test_error_text_leaves_the_parameters_out():
    err = exc.StatementError(
        "boom",
        "SELECT 1 FROM users WHERE email = %(email)s",
        {"email": "alice@example.com"},
        ValueError("x"),
        hide_parameters=db.sync_engine.hide_parameters,
    )
    assert "alice@example.com" not in str(err)


# An error whose PostgreSQL message does not quote the value itself (some do,
# e.g. "invalid input syntax for type integer: ..."): what is left is SQLAlchemy's.
_FAILING = text("SELECT CAST(:email AS text) FROM no_such_table")


def test_a_real_sql_error_leaves_the_parameters_out():
    with pytest.raises(exc.DBAPIError) as raised, db.SyncSessionLocal() as session:
        session.execute(_FAILING, {"email": "alice@example.com"})
    assert "alice@example.com" not in str(raised.value)
    assert "parameters hidden" in str(raised.value)


@pytest.mark.asyncio
async def test_the_async_engine_leaves_the_parameters_out():
    with pytest.raises(exc.DBAPIError) as raised:
        async with db.AsyncSessionLocal() as session:
            await session.execute(_FAILING, {"email": "alice@example.com"})
    assert "alice@example.com" not in str(raised.value)
    assert "parameters hidden" in str(raised.value)
