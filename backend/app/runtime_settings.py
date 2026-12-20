"""Runtime settings: the one ``runtime_settings`` row that admins change at runtime.

It holds the retention policy, the pilot-mode switch and the links to the
operator's privacy notice and imprint. The environment seeds the row once:
migration 0003 on the upgrade or fresh install that adds the table (0008 for the
links), the first read here when the row is missing (restored or truncated
database). After that the row wins, except for the retention policy while
``RETENTION_LOCKED=true`` (rules in app/privacy/policy.py) and the links while
``LEGAL_LINKS_LOCKED=true``.

Async helpers for the API, ``*_sync`` twins for the worker, the maintenance
service and the CLI.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import settings
from app.db import async_engine, sync_engine
from app.models import RuntimeSettings, User
from app.privacy import policy

ROW_ID = 1


def seed_values(*, has_accounts: bool) -> dict[str, Any]:
    """Column values of a newly seeded row, from the environment.

    With accounts present (they existed before the row) the row starts in
    dry_run at most and the upgrade preview is required (policy.seed_mode)."""
    env = policy.env_policy(settings)
    mode, preview_required = policy.seed_mode(env.mode, has_accounts=has_accounts)
    values = policy.to_columns(env)
    values.update(
        id=ROW_ID,
        retention_mode=mode,
        retention_preview_required=preview_required,
        pilot_mode=settings.pilot_mode,
        privacy_url=settings.privacy_url,
        imprint_url=settings.imprint_url,
    )
    return values


def _seed_statement(has_accounts: bool):
    values = seed_values(has_accounts=has_accounts)
    return insert(RuntimeSettings).values(**values).on_conflict_do_nothing(index_elements=["id"])


_ACCOUNTS_EXIST = select(exists().select_from(User))


def _require(row: RuntimeSettings | None) -> RuntimeSettings:
    # Not an assert: `python -O` strips those, and callers would then fail later and
    # far from the cause (or act on a missing row).
    if row is None:
        raise RuntimeError("runtime_settings row missing after seeding")
    return row


async def get_row(db: AsyncSession, *, for_update: bool = False) -> RuntimeSettings:
    """The settings row, seeded first if it is missing. ``for_update`` locks it
    until the session's transaction ends."""
    row = await db.get(RuntimeSettings, ROW_ID, with_for_update=for_update, populate_existing=True)
    if row is None:
        # Seed in a transaction of its own, so it never depends on the caller's.
        async with async_engine.begin() as conn:
            has_accounts = (await conn.execute(_ACCOUNTS_EXIST)).scalar_one()
            await conn.execute(_seed_statement(has_accounts))
        row = await db.get(
            RuntimeSettings, ROW_ID, with_for_update=for_update, populate_existing=True
        )
    return _require(row)


def get_row_sync(db: Session, *, for_update: bool = False) -> RuntimeSettings:
    row = db.get(RuntimeSettings, ROW_ID, with_for_update=for_update, populate_existing=True)
    if row is None:
        with sync_engine.begin() as conn:
            has_accounts = conn.execute(_ACCOUNTS_EXIST).scalar_one()
            conn.execute(_seed_statement(has_accounts))
        row = db.get(RuntimeSettings, ROW_ID, with_for_update=for_update, populate_existing=True)
    return _require(row)


def stored_policy(row: RuntimeSettings) -> policy.RetentionPolicy:
    return policy.RetentionPolicy(**policy.from_columns(row))


def effective_retention(row: RuntimeSettings) -> policy.EffectiveRetention:
    """What applies now: the stored policy, or the environment's when locked,
    with the mode capped while the upgrade preview is pending."""
    return policy.resolve(
        stored=stored_policy(row),
        env=policy.env_policy(settings),
        locked=settings.retention_locked,
        preview_required=row.retention_preview_required,
    )


async def get_effective_retention(db: AsyncSession) -> policy.EffectiveRetention:
    return effective_retention(await get_row(db))


def get_effective_retention_sync(db: Session) -> policy.EffectiveRetention:
    return effective_retention(get_row_sync(db))


async def pilot_mode_enabled(db: AsyncSession) -> bool:
    return (await get_row(db)).pilot_mode


def pilot_mode_enabled_sync(db: Session) -> bool:
    return get_row_sync(db).pilot_mode


@dataclass(frozen=True)
class LegalLinks:
    """The operator's privacy notice and imprint (decision D15); "" = no link."""

    privacy_url: str
    imprint_url: str


def env_legal_links() -> LegalLinks:
    """``PRIVACY_URL`` and ``IMPRINT_URL``: the initial values, and what applies
    while ``LEGAL_LINKS_LOCKED=true``."""
    return LegalLinks(privacy_url=settings.privacy_url, imprint_url=settings.imprint_url)


def effective_legal_links(row: RuntimeSettings) -> LegalLinks:
    """What the app links now: the stored links, or the environment's when locked."""
    if settings.legal_links_locked:
        return env_legal_links()
    return LegalLinks(privacy_url=row.privacy_url, imprint_url=row.imprint_url)


async def get_effective_legal_links(db: AsyncSession) -> LegalLinks:
    # Locked, the row does not matter: no database read at all.
    if settings.legal_links_locked:
        return env_legal_links()
    return effective_legal_links(await get_row(db))
