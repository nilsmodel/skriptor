"""Database engines and session factories.

The API tier uses the async engine; the Celery worker and Alembic use the sync
engine. Both share the psycopg3 driver.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    pass


# SQL errors render their bound parameters ("[parameters: ...]") into the
# exception text, and every logged traceback carries that text to stdout: e-mail
# addresses, filenames, the addresses of a person being erased. Both engines
# leave them out (docs/DATENSCHUTZ.md, logging policy in app/logging_config.py).
HIDE_PARAMETERS = True

# ---- Async (API) --------------------------------------------------------
async_engine = create_async_engine(
    settings.database_url_async,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20,
    future=True,
    hide_parameters=HIDE_PARAMETERS,
)
AsyncSessionLocal = async_sessionmaker(async_engine, expire_on_commit=False, class_=AsyncSession)


async def get_db() -> AsyncIterator[AsyncSession]:
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


# ---- Sync (worker / alembic) -------------------------------------------
sync_engine = create_engine(
    settings.database_url_sync,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
    future=True,
    hide_parameters=HIDE_PARAMETERS,
)
SyncSessionLocal = sessionmaker(sync_engine, expire_on_commit=False, class_=Session)


def get_sync_db() -> Iterator[Session]:
    with SyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            session.rollback()
            raise
