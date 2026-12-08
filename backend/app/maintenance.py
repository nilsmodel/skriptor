"""Maintenance service: runs retention (app/privacy/retention.py) on a schedule and
when an admin asks for a run.

Runs as its own container from the api image (``python -m app.maintenance``,
service ``maintenance`` in docker-compose.yml), independent of the cpu/gpu
profiles and without the ML stack (decision D1). The loop polls every
``POLL_SECONDS``:

- an admin requested a run (``runtime_settings.retention_run_requested_at``):
  run now ("manual");
- ``RETENTION_INTERVAL_SECONDS`` passed since the last run (the first run comes
  right after the start): a scheduled run ("schedule");
- otherwise, if the runtime settings changed since the last run: reconcile only
  the bucket lifecycle rules, so a longer period or a switch to preview/off
  reaches MinIO within a poll instead of an interval;
- a run that finds another one holding the advisory lock (the CLI) is skipped
  and tried again at the next poll;
- the heartbeat file is touched on every poll and between the items of a run;
  ``python -m app.maintenance --healthcheck`` checks its age (compose
  healthcheck);
- SIGTERM/SIGINT end the loop: a run in progress stops after the current item,
  records itself and the process exits;
- once a day (the first time right after the start) Redis is asked to rewrite
  its append-only file (``BGREWRITEAOF``, T87-17): the AOF otherwise keeps
  every write since the last rewrite, including sessions, lockout counters and
  queue messages long deleted or expired, until it has doubled in size (Redis'
  own rewrite trigger, rarely reached on a small installation).
- the erasure journal (app/privacy/journal.py, T87-16): new entries are
  appended to the journal file outside the database at every poll; once a day
  (the first time right after the start, which is when a restored database
  shows) old entries are pruned and a warning is logged if the journal names
  accounts or jobs that exist again.

An error never ends the loop (database or storage down): it is logged with its
type only, and the loop waits ``RETRY_SECONDS`` before it tries again.

Only the standard library is imported at module level, so the healthcheck
starts fast and needs no database.
"""

from __future__ import annotations

import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

POLL_SECONDS = 30
# After a failed poll (database or storage down), wait this long before the next try.
RETRY_SECONDS = 300
HEARTBEAT_FILE = Path(
    os.environ.get("MAINTENANCE_HEARTBEAT_FILE", "/tmp/skriptor-maintenance")  # nosec B108  # touch-only heartbeat on the container's private tmpfs  # noqa: S108
)
# Older than this, the healthcheck fails. A run touches it between items; one
# item (an account erasure with many objects) may take a few minutes.
HEARTBEAT_MAX_AGE_SECONDS = 600
# A run asks "stop?" between items, often many per second: touch at most this often.
_HEARTBEAT_EVERY_SECONDS = 10.0
# Seconds between two rewrites of Redis' append-only file.
AOF_REWRITE_SECONDS = 86400
# Seconds between two prunes of the erasure journal.
JOURNAL_PRUNE_SECONDS = 86400


def _log():
    from app.logging_config import get_logger

    return get_logger("maintenance")


class Maintenance:
    """The scheduling loop. Clock, run, settings access and heartbeat are
    injectable for tests; the defaults are the retention engine's."""

    def __init__(
        self,
        *,
        interval: float | None = None,
        poll: float = POLL_SECONDS,
        retry: float = RETRY_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        run: Callable[..., Any] | None = None,
        state: Callable[[], tuple[datetime | None, datetime | None]] | None = None,
        clear_request: Callable[[datetime], None] | None = None,
        sync_lifecycle: Callable[[], Any] | None = None,
        heartbeat: Callable[[], None] | None = None,
        aof_rewrite: Callable[[], Any] | None = None,
        aof_interval: float = AOF_REWRITE_SECONDS,
        journal: Callable[..., Any] | None = None,
        journal_prune_interval: float = JOURNAL_PRUNE_SECONDS,
    ) -> None:
        if None in (interval, run, state, clear_request, sync_lifecycle):
            from app.config import settings
            from app.privacy import retention

            interval = interval or settings.retention_interval_seconds
            run = run or retention.run_retention
            state = state or retention.settings_state
            clear_request = clear_request or retention.clear_run_request
            sync_lifecycle = sync_lifecycle or retention.sync_lifecycle
        self.interval = float(interval)
        self.poll = poll
        self.retry = retry
        self.clock = clock
        self._run = run
        self._state = state
        self._clear_request = clear_request
        self._sync_lifecycle = sync_lifecycle
        self._heartbeat = heartbeat or touch_heartbeat
        self._aof_rewrite = aof_rewrite or rewrite_redis_aof
        self.aof_interval = float(aof_interval)
        self.next_aof = clock()  # the first rewrite right after the start
        self._journal = journal or erasure_journal_tick
        self.journal_prune_interval = float(journal_prune_interval)
        self.next_journal_prune = clock()  # the first prune right after the start
        self._last_beat: float | None = None
        self.stop = threading.Event()
        self.next_scheduled = clock()  # the first run right after the start
        self.not_before = clock()  # back-off after a failure
        # Settings version (updated_at) the lifecycle rules were last reconciled for.
        self.lifecycle_version: datetime | None = None

    def beat(self, *, force: bool = False) -> None:
        now = self.clock()
        if force or self._last_beat is None or now - self._last_beat >= _HEARTBEAT_EVERY_SECONDS:
            self._heartbeat()
            self._last_beat = now

    def should_stop(self) -> bool:
        """Called by the engine between items: keeps the heartbeat fresh."""
        self.beat()
        return self.stop.is_set()

    def tick(self) -> str | None:
        """One poll. Returns what ran ("manual", "schedule", "lifecycle") or None
        (nothing due, backing off, or another process holds the run lock)."""
        self.beat(force=True)
        if self.clock() < self.not_before:
            return None
        if self.clock() >= self.next_aof:
            self.next_aof = self.clock() + self.aof_interval
            self._aof_rewrite()  # never raises
        prune = self.clock() >= self.next_journal_prune
        if prune:
            self.next_journal_prune = self.clock() + self.journal_prune_interval
        self._journal(prune_now=prune)  # never raises
        requested, version = self._state()
        if requested is not None:
            trigger = "manual"
        elif self.clock() >= self.next_scheduled:
            trigger = "schedule"
        elif version != self.lifecycle_version:
            if self._sync_lifecycle() is None:
                return None  # a run holds the lock; it reconciles, or we retry
            self.lifecycle_version = version
            return "lifecycle"
        else:
            return None
        result = self._run(trigger=trigger, should_stop=self.should_stop)
        if result is None:
            # Another run (the CLI) holds the lock: try again at the next poll.
            return None
        if requested is not None:
            self._clear_request(requested)
        # The run reconciled the lifecycle with the settings read before it; a
        # change made during the run is picked up at the next poll.
        self.lifecycle_version = version
        # A manual run also counts as the scheduled one.
        self.next_scheduled = self.clock() + self.interval
        return trigger

    def serve(self) -> None:
        log = _log()
        log.info("maintenance_started", interval_seconds=self.interval, poll_seconds=self.poll)
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 — the loop must survive outages
                # Type only: the text may carry SQL parameters.
                log.error("maintenance_tick_failed", error=type(exc).__name__)
                self.not_before = self.clock() + self.retry
            self.stop.wait(self.poll)
        log.info("maintenance_stopped")


def rewrite_redis_aof() -> bool:
    """Ask Redis for a background rewrite of its append-only file (the rewritten
    file holds only the current keys). Returns False when Redis refused or was
    unreachable (logged; tried again a day later); never raises."""
    from redis.exceptions import RedisError

    from app.redis_client import sync_ratelimit_redis

    try:
        sync_ratelimit_redis().bgrewriteaof()
    except RedisError as exc:  # e.g. a rewrite is running already
        _log().warning("redis_aof_rewrite_failed", error=type(exc).__name__)
        return False
    _log().info("redis_aof_rewrite_started")
    return True


def erasure_journal_tick(*, prune_now: bool) -> None:
    """Mirror the erasure journal to its file; prune it when due. Never raises."""
    from app.privacy.journal import maintenance_tick

    maintenance_tick(prune_now=prune_now)


def touch_heartbeat() -> None:
    try:
        HEARTBEAT_FILE.touch()
    except OSError:
        pass


def healthcheck(max_age: float = HEARTBEAT_MAX_AGE_SECONDS) -> int:
    """0 when the loop touched the heartbeat file recently, 1 otherwise."""
    try:
        age = time.time() - HEARTBEAT_FILE.stat().st_mtime
    except OSError:
        return 1
    return 0 if age <= max_age else 1


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["--healthcheck"]:
        return healthcheck()
    if args:
        print("usage: python -m app.maintenance [--healthcheck]", file=sys.stderr)
        return 2
    from app.logging_config import configure_logging

    configure_logging()
    service = Maintenance()

    def _stop(signum: int, _frame: Any) -> None:
        _log().info("maintenance_stopping", signal=signal.Signals(signum).name)
        service.stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    service.serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
