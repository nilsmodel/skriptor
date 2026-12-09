"""Job data access (app/jobs/repository.py) against the real database: one upload per
job under concurrency (the advisory lock, a replay of the same request), idempotency
keys, lookups and listings scoped to their owner, and what counts as an unfinished job
or a shared upload."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text

from app.db import AsyncSessionLocal, SyncSessionLocal
from app.jobs import repository as repo
from app.models import Job, JobStatus

# `client` is requested only for its teardown (disposes this loop's async engine).
pytestmark = pytest.mark.asyncio

# Idempotency-Key header values of two requests.
FIRST_REQUEST, SECOND_REQUEST = "req-a", "req-b"
_T0 = datetime(2026, 11, 1, tzinfo=UTC)


def _upload_key(user) -> str:
    return f"uploads/{user.id}/{uuid.uuid4()}/source.wav"


def _jobs_with_input(key: str) -> list[Job]:
    with SyncSessionLocal() as db:
        return list(db.execute(select(Job).where(Job.input_key == key)).scalars())


def _upload_locks(key: str) -> int:
    """Granted advisory locks on the upload ``key`` (the lock create_job takes; a
    bigint lock shows its high and low 32 bits as classid and objid)."""
    stmt = text(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted"
        " AND objsubid = 1"
        " AND ((classid::bigint << 32) | objid::bigint) = hashtext(:name)::bigint"
    )
    with SyncSessionLocal() as db:
        return db.execute(stmt, {"name": f"upload:{key}"}).scalar_one()


async def _waits_for_a_lock(task: asyncio.Task) -> bool:
    """Let ``task`` run until it ends (False) or waits for an advisory lock (True)."""
    stmt = text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
    async with AsyncSessionLocal() as observer, asyncio.timeout(10):
        while not task.done():
            if (await observer.execute(stmt)).scalar_one():
                return True
    return False


def _pause_after_the_upload_check(monkeypatch, db, during) -> list:
    """Run ``during()`` inside create_job on ``db``, right after its check that no job
    uses the upload (the EXISTS query): it holds the upload's lock and has not
    committed yet. The list it returns gets what ``during`` returned once it ran.

    The hook is the session's execute of that EXISTS query. Should create_job stop
    issuing it, ``during`` never runs and the list stays empty: the tests compare it
    with the expected outcome, so they fail instead of passing without a race."""
    real_execute = db.execute
    ran: list = []

    async def _execute(statement, *args, **kwargs):
        result = await real_execute(statement, *args, **kwargs)
        if not ran and "EXISTS" in str(statement):
            ran.append(await during())
        return result

    monkeypatch.setattr(db, "execute", _execute)
    return ran


async def _create(db, user, key: str, *, idempotency_key: str | None = None):
    return await repo.create_job(
        db,
        user_id=user.id,
        object_key=key,
        original_filename="a.wav",
        params={},
        idempotency_key=idempotency_key,
    )


# ---- one upload, one job ---------------------------------------------------------
async def test_upload_already_used_ends_the_transaction_and_its_lock(
    client, create_user, create_job, monkeypatch
):
    user = create_user()
    key = _upload_key(user)
    create_job(user, input_key=key)

    async def _locks_during_the_check() -> int:
        return _upload_locks(key)

    async with AsyncSessionLocal() as db:
        held = _pause_after_the_upload_check(monkeypatch, db, _locks_during_the_check)
        with pytest.raises(repo.UploadAlreadyUsed):
            await _create(db, user, key, idempotency_key=SECOND_REQUEST)
        # The check ran under the upload's lock, and the rollback freed it for the
        # next request while this session is still open.
        assert held == [1]
        assert _upload_locks(key) == 0
    assert len(_jobs_with_input(key)) == 1


async def test_a_second_job_on_the_upload_waits_for_the_first_and_is_refused(
    client, create_user, monkeypatch
):
    user = create_user()
    key, other_key = _upload_key(user), _upload_key(user)
    tasks: dict[str, asyncio.Task] = {}

    async def _meanwhile() -> dict:
        # The first request checked the upload, holds its lock and has not committed.
        observed = {"held": _upload_locks(key)}
        # A job on another upload is not held up by it ...
        tasks["other"] = asyncio.create_task(_create(other_db, user, other_key))
        observed["other upload waits"] = await _waits_for_a_lock(tasks["other"])
        # ... one on the same upload waits until the first request ends.
        tasks["second"] = asyncio.create_task(_create(second_db, user, key))
        observed["same upload waits"] = await _waits_for_a_lock(tasks["second"])
        return observed

    async with (
        AsyncSessionLocal() as first_db,
        AsyncSessionLocal() as second_db,
        AsyncSessionLocal() as other_db,
    ):
        seen = _pause_after_the_upload_check(monkeypatch, first_db, _meanwhile)
        first, created = await _create(first_db, user, key)
        (second,) = await asyncio.gather(tasks["second"], return_exceptions=True)
        other, other_created = await tasks["other"]
    assert seen == [{"held": 1, "other upload waits": False, "same upload waits": True}]
    assert (created, other_created) == (True, True)
    # Once the first committed, the second saw its job: refused, not a second job.
    assert isinstance(second, repo.UploadAlreadyUsed)
    assert [j.id for j in _jobs_with_input(key)] == [first.id]
    assert [j.id for j in _jobs_with_input(other_key)] == [other.id]


async def test_a_concurrent_replay_gets_the_job_its_twin_created(client, create_user, monkeypatch):
    user = create_user()
    key = _upload_key(user)
    tasks: dict[str, asyncio.Task] = {}

    async def _meanwhile() -> bool:
        # The same request (same Idempotency-Key) sent again finds no job yet and
        # waits for the upload's lock until the first one commits.
        tasks["twin"] = asyncio.create_task(
            _create(twin_db, user, key, idempotency_key=FIRST_REQUEST)
        )
        return await _waits_for_a_lock(tasks["twin"])

    async with AsyncSessionLocal() as first_db, AsyncSessionLocal() as twin_db:
        waited = _pause_after_the_upload_check(monkeypatch, first_db, _meanwhile)
        first, created = await _create(first_db, user, key, idempotency_key=FIRST_REQUEST)
        replay, replay_created = await tasks["twin"]
    assert waited == [True]
    assert (created, replay_created) == (True, False)
    assert replay.id == first.id
    assert len(_jobs_with_input(key)) == 1


# ---- scoped to the owner -----------------------------------------------------------
async def test_an_idempotency_key_replays_only_the_callers_own_job(client, create_user, create_job):
    alice, bob = create_user(), create_user()
    alices = create_job(alice, idempotency_key=FIRST_REQUEST)
    async with AsyncSessionLocal() as db:
        # Bob sends the key Alice used: a new job of his own, not hers replayed.
        job, created = await _create(db, bob, _upload_key(bob), idempotency_key=FIRST_REQUEST)
        assert created is True
        assert job.user_id == bob.id
        assert job.id != alices.id
        replay, created = await _create(
            db, alice, _upload_key(alice), idempotency_key=FIRST_REQUEST
        )
    assert (replay.id, created) == (alices.id, False)


async def test_get_job_takes_a_uuid_and_is_scoped_to_its_owner(client, create_user, create_job):
    owner, other = create_user(), create_user()
    job = create_job(owner)
    async with AsyncSessionLocal() as db:
        found = await repo.get_job(db, job.id, user_id=owner.id, is_admin=False)
        assert found is not None and found.id == job.id
        assert await repo.get_job(db, job.id, user_id=other.id, is_admin=False) is None
        as_admin = await repo.get_job(db, job.id, user_id=other.id, is_admin=True)
        assert as_admin is not None and as_admin.id == job.id
        assert await repo.get_job(db, "not-a-uuid", user_id=owner.id, is_admin=True) is None


async def test_list_jobs_shows_other_accounts_only_to_admins_newest_first(
    client, create_user, create_job
):
    alice, bob = create_user(), create_user()
    old = create_job(alice, created_at=_T0)
    new = create_job(alice, created_at=_T0 + timedelta(hours=2))
    bobs = create_job(bob, created_at=_T0 + timedelta(hours=1))

    async def _ids(**kwargs) -> tuple[list[uuid.UUID], int]:
        jobs, total = await repo.list_jobs(db, **kwargs)
        return [j.id for j in jobs], total

    async with AsyncSessionLocal() as db:
        # "All users" is an admin's scope: anyone else still gets only their own jobs.
        assert await _ids(user_id=alice.id, is_admin=False, all_users=True) == (
            [new.id, old.id],
            2,
        )
        assert await _ids(user_id=alice.id, is_admin=True, all_users=True) == (
            [new.id, bobs.id, old.id],
            3,
        )
        assert await _ids(user_id=alice.id, is_admin=True, all_users=True, limit=1, offset=1) == (
            [bobs.id],
            3,
        )
        assert await _ids(user_id=bob.id, is_admin=True) == ([bobs.id], 1)


async def test_an_upload_is_shared_only_with_other_jobs_of_its_owner(
    client, create_user, create_job
):
    alice, bob = create_user(), create_user()
    key = _upload_key(alice)
    first = create_job(alice, input_key=key)

    async def _shared(job) -> bool:
        row = await repo.get_job(db, job.id, user_id=job.user_id, is_admin=False)
        return await repo.media_shared(db, row)

    async with AsyncSessionLocal() as db:
        assert await _shared(first) is False
        # Another account's job never keeps this account's media.
        create_job(bob, input_key=key)
        assert await _shared(first) is False
        second = create_job(alice, input_key=key)
        assert await _shared(first) is True
        assert await _shared(second) is True


# ---- unfinished jobs ---------------------------------------------------------------
async def test_active_job_count_ignores_finished_and_foreign_jobs(client, create_user, create_job):
    user, other = create_user(), create_user()
    for st in (JobStatus.pending, JobStatus.queued, JobStatus.running):
        create_job(user, status=st)
    for st in (JobStatus.succeeded, JobStatus.failed, JobStatus.canceled):
        create_job(user, status=st)
    create_job(other, status=JobStatus.running)
    async with AsyncSessionLocal() as db:
        assert await repo.count_active_jobs(db, user.id) == 3
        assert await repo.count_active_jobs(db, other.id) == 1
        total = (await db.execute(select(func.count()).select_from(Job))).scalar_one()
    assert total == 7
