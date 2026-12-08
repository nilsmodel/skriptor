"""Runtime settings row and migration 0003: seeding from the environment, the
upgrade preview on existing installations, CHECK constraints, a working
downgrade, and models that match the migrated schema."""

from __future__ import annotations

import pathlib
from datetime import UTC, datetime, timedelta

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, delete, inspect, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from alembic import command
from app.config import settings
from app.db import SyncSessionLocal
from app.models import ApprovalStatus, Job, JobStatus, RuntimeSettings, User
from app.runtime_settings import (
    get_effective_retention,
    get_effective_retention_sync,
    get_row,
    get_row_sync,
    pilot_mode_enabled_sync,
)

_ALEMBIC_DIR = pathlib.Path(__file__).resolve().parent.parent / "alembic"


def _alembic(action: str, revision: str) -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(_ALEMBIC_DIR))
    getattr(command, action)(cfg, revision)


def _row() -> RuntimeSettings:
    with SyncSessionLocal() as db:
        return db.get(RuntimeSettings, 1)


def _drop_row() -> None:
    with SyncSessionLocal() as db:
        db.execute(delete(RuntimeSettings))
        db.commit()


# ---- Fresh state (what the test harness seeds) ----------------------------------
def test_fresh_installation_takes_the_environment_without_preview():
    row = _row()
    assert row.retention_mode == "dry_run"  # RETENTION_MODE is unset in the tests
    assert row.retention_preview_required is False
    assert (row.retention_transcript_days, row.retention_audit_days) == (30, 90)
    assert row.pilot_mode is False
    with SyncSessionLocal() as db:
        eff = get_effective_retention_sync(db)
    assert eff.mode == "dry_run" and not eff.deletes


# ---- Lazy seed when the row is missing --------------------------------------------
def test_missing_row_is_seeded_from_env_without_accounts(monkeypatch):
    _drop_row()
    monkeypatch.setattr(settings, "retention_mode", "on")
    monkeypatch.setattr(settings, "pilot_mode", True)
    with SyncSessionLocal() as db:
        row = get_row_sync(db)
        assert (row.retention_mode, row.retention_preview_required) == ("on", False)
        assert pilot_mode_enabled_sync(db) is True


def test_missing_row_with_accounts_requires_the_preview(create_user, monkeypatch):
    create_user()
    _drop_row()
    monkeypatch.setattr(settings, "retention_mode", "on")
    with SyncSessionLocal() as db:
        row = get_row_sync(db)
        assert (row.retention_mode, row.retention_preview_required) == ("dry_run", True)
        assert get_effective_retention_sync(db).mode == "dry_run"


@pytest.mark.asyncio
async def test_async_loader_seeds_and_agrees_with_sync(client, create_user, monkeypatch):
    create_user()
    _drop_row()
    monkeypatch.setattr(settings, "retention_mode", "on")
    monkeypatch.setattr(settings, "retention_locked", True)
    from app.db import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        row = await get_row(db)
        assert row.retention_preview_required is True
        eff = await get_effective_retention(db)
    # Locked to RETENTION_MODE=on, but the upgrade preview still holds.
    assert eff.locked and eff.policy.mode == "on" and eff.mode == "dry_run"
    with SyncSessionLocal() as db:
        assert get_effective_retention_sync(db) == eff


# ---- A row that stays missing fails loudly (no assert: python -O strips those) -----
class _NoRowSession:
    """Never finds the row, as if it were deleted again right after the seed."""

    def get(self, *_args, **_kwargs):
        return None


class _NoRowAsyncSession:
    async def get(self, *_args, **_kwargs):
        return None


def test_row_still_missing_after_the_seed_raises():
    with pytest.raises(RuntimeError, match="missing after seeding"):
        get_row_sync(_NoRowSession())


@pytest.mark.asyncio
async def test_async_row_still_missing_after_the_seed_raises(client):
    with pytest.raises(RuntimeError, match="missing after seeding"):
        await get_row(_NoRowAsyncSession())


# ---- The database refuses inconsistent policies ------------------------------------
@pytest.mark.parametrize(
    "values",
    [
        {"id": 2},
        {"retention_mode": "preview"},
        {"retention_audit_days": -1},
        {"retention_transcript_days": 0, "retention_job_days": 10},
        {"retention_transcript_days": 30, "retention_job_days": 10},
        {"retention_audit_days": 30, "retention_audit_network_days": 31},
        {"retention_inactive_account_days": 5},
    ],
)
def test_check_constraints(values):
    with SyncSessionLocal() as db, pytest.raises(IntegrityError):
        db.execute(update(RuntimeSettings).where(RuntimeSettings.id == 1).values(**values))
        db.commit()
    assert _row().retention_mode == "dry_run"  # unchanged


# ---- Migration 0003 ------------------------------------------------------------------
def _columns(table: str) -> set[str]:
    engine = create_engine(settings.database_url_sync)
    try:
        return {c["name"] for c in inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


def test_migration_0003_upgrade_keeps_data_and_starts_in_preview(
    create_user, create_job, monkeypatch
):
    old_login = datetime(2026, 1, 5, tzinfo=UTC)
    user = create_user()
    with SyncSessionLocal() as db:
        db.get(User, user.id).last_login_at = old_login
        db.commit()
    job = create_job(user, status=JobStatus.succeeded, finished_at=datetime(2026, 2, 1, tzinfo=UTC))

    try:
        _alembic("downgrade", "0002")
        assert "last_activity_at" not in _columns("users")
        assert "media_purged_at" not in _columns("jobs")
        engine = create_engine(settings.database_url_sync)
        try:
            with engine.connect() as conn:
                assert not conn.execute(text("SELECT to_regclass('runtime_settings')")).scalar_one()
                assert not conn.execute(
                    text("SELECT 1 FROM pg_type WHERE typname = 'approval_status'")
                ).first()
        finally:
            engine.dispose()

        # The operator locked retention to RETENTION_MODE=on before upgrading.
        monkeypatch.setattr(settings, "retention_mode", "on")
        monkeypatch.setattr(settings, "retention_locked", True)
        before = datetime.now(UTC)
    finally:
        _alembic("upgrade", "head")

    with SyncSessionLocal() as db:
        u = db.get(User, user.id)
        # Existing accounts: activity = migration time, approved, notifications on.
        # (database and test clocks may differ slightly)
        skew = timedelta(seconds=30)
        assert before - skew <= u.last_activity_at <= datetime.now(UTC) + skew
        assert u.last_login_at == old_login
        assert u.approval_status == ApprovalStatus.approved
        assert u.notify_on_completion is True
        assert u.deletion_requested_at is None
        j = db.get(Job, job.id)
        assert j.finished_at == datetime(2026, 2, 1, tzinfo=UTC)
        assert (j.media_purged_at, j.artifacts_purged_at) == (None, None)

        row = db.get(RuntimeSettings, 1)
        assert (row.retention_mode, row.retention_preview_required) == ("dry_run", True)
        eff = get_effective_retention_sync(db)
    # Locked to the environment's "on", but nothing is deleted before an admin activates.
    assert eff.locked and eff.policy.mode == "on"
    assert eff.mode == "dry_run"


def test_migration_0003_fresh_installation_takes_the_env_mode(monkeypatch):
    try:
        _alembic("downgrade", "0002")
        monkeypatch.setattr(settings, "retention_mode", "on")
        monkeypatch.setattr(settings, "pilot_mode", True)
        monkeypatch.setattr(settings, "retention_audit_days", 180)
    finally:
        _alembic("upgrade", "head")
    row = _row()
    assert (row.retention_mode, row.retention_preview_required) == ("on", False)
    assert row.pilot_mode is True
    assert row.retention_audit_days == 180


def test_migration_0003_keeps_an_explicit_off_on_upgrade(create_user, monkeypatch):
    create_user()
    try:
        _alembic("downgrade", "0002")
        monkeypatch.setattr(settings, "retention_mode", "off")
    finally:
        _alembic("upgrade", "head")
    row = _row()
    assert (row.retention_mode, row.retention_preview_required) == ("off", True)


def test_migration_0003_downgrade_keeps_erasures_and_the_pilot_gate(create_user):
    waiting = create_user(approval_status=ApprovalStatus.pending)
    approved = create_user()
    leaving = create_user(deletion_requested_at=datetime.now(UTC), disabled=True)
    try:
        # A confirmed erasure that the older code could never finish: refused, and
        # the whole downgrade is rolled back (still at head).
        with pytest.raises(DBAPIError, match="finish-erasures"):
            _alembic("downgrade", "0002")
        assert {"approval_status", "deletion_requested_by"} <= _columns("users")
        with SyncSessionLocal() as db:
            db.delete(db.get(User, leaving.id))  # the erasure has finished
            db.commit()

        _alembic("downgrade", "0002")
        engine = create_engine(settings.database_url_sync)
        try:
            with engine.connect() as conn:
                rows = dict(conn.execute(text("SELECT id, disabled FROM users")).all())
        finally:
            engine.dispose()
        # A waiting account must not come out of the downgrade as a usable one.
        assert rows == {waiting.id: True, approved.id: False}
    finally:
        _alembic("upgrade", "head")


def test_models_match_the_migrated_schema():
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from app.db import Base

    engine = create_engine(settings.database_url_sync)
    try:
        with engine.connect() as conn:
            diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    finally:
        engine.dispose()
    assert diff == []


def test_new_users_default_to_approved_with_activity(create_user):
    user = create_user()
    with SyncSessionLocal() as db:
        u = db.execute(select(User).where(User.id == user.id)).scalar_one()
    assert u.approval_status == ApprovalStatus.approved
    assert u.last_activity_at is not None
    assert u.notify_on_completion is True
