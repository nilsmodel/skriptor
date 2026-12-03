"""Argon2id hashing + password policy."""

import asyncio
import threading
import time

import pytest
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.security import passwords
from app.security.passwords import (
    MIN_PASSWORD_LENGTH,
    hash_password,
    hash_password_async,
    needs_rehash,
    validate_password_policy,
    verify_password,
    verify_password_async,
)

pytestmark = pytest.mark.unit


def test_hash_verify_roundtrip():
    h = hash_password("correct horse battery staple")
    assert h.startswith("$argon2")
    assert verify_password("correct horse battery staple", h) is True
    assert needs_rehash(h) is False


def test_wrong_password_fails():
    h = hash_password("s3cret-passphrase-123")
    assert verify_password("nope", h) is False


def test_verify_none_hash():
    assert verify_password("whatever", None) is False


def test_weaker_parameters_need_rehash():
    weak = PasswordHash((Argon2Hasher(time_cost=1, memory_cost=8192, parallelism=1),))
    old = weak.hash("an-old-passphrase")
    assert verify_password("an-old-passphrase", old) is True  # still verifies ...
    assert needs_rehash(old) is True  # ... but is due for an upgrade


def test_policy_rejects_short():
    errs = validate_password_policy("a" * (MIN_PASSWORD_LENGTH - 1))
    assert errs


def test_policy_accepts_ok():
    assert validate_password_policy("a" * MIN_PASSWORD_LENGTH) == []


@pytest.mark.asyncio
async def test_async_hash_verify_roundtrip():
    h = await hash_password_async("correct horse battery staple")
    assert h.startswith("$argon2")
    assert await verify_password_async("correct horse battery staple", h) is True
    assert await verify_password_async("nope", h) is False
    assert await verify_password_async("whatever", None) is False


@pytest.mark.asyncio
async def test_async_verify_runs_off_loop_and_is_bounded(monkeypatch):
    """Argon2 must leave the event-loop thread, and exactly N runs may overlap."""
    limit = passwords._MAX_CONCURRENT_HASHES
    loop_thread = threading.get_ident()
    # Passes only once `limit` runs are inside at the same time: a serialising
    # wrapper (or one running on the loop thread) breaks it after the timeout.
    together = threading.Barrier(limit, timeout=5)
    lock = threading.Lock()
    state = {"running": 0, "peak": 0, "threads": set()}

    def fake_verify(password, password_hash):
        with lock:
            state["running"] += 1
            state["peak"] = max(state["peak"], state["running"])
            state["threads"].add(threading.get_ident())
        together.wait()
        time.sleep(0.02)  # give a run beyond the limit the chance to show up in the peak
        with lock:
            state["running"] -= 1
        return True

    monkeypatch.setattr(passwords, "verify_password", fake_verify)
    calls = 3 * limit
    results = await asyncio.gather(*(verify_password_async("pw", "h") for _ in range(calls)))
    assert results == [True] * calls
    assert loop_thread not in state["threads"]
    assert state["peak"] == limit
