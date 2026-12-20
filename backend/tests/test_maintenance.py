"""Maintenance service (app/maintenance.py): the scheduling loop with a fake clock,
the heartbeat and healthcheck, its wiring to the real retention engine, and the
compose service that runs it (decision D1, D11)."""

from __future__ import annotations

import os
import pathlib
import re
import subprocess  # nosec B404  # test harness: fixed argv lists, no shell
import sys
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import yaml

from app import maintenance
from app.maintenance import Maintenance

_ROOT = pathlib.Path(__file__).resolve().parents[2]
T0 = datetime(2026, 12, 1, tzinfo=UTC)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Fakes:
    """Recorders for what the loop calls."""

    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.runs: list[str] = []
        self.requested: datetime | None = None
        self.version: datetime | None = T0
        self.cleared: list[datetime] = []
        self.synced = 0
        self.lock_busy = False
        self.beats = 0
        self.fail_state = False
        self.aof_rewrites: list[float] = []
        self.journal_ticks: list[bool] = []

    def run(self, *, trigger, should_stop):
        if self.lock_busy:
            return None
        self.runs.append(trigger)
        self.clock.now += 5  # a run takes a while
        return SimpleNamespace(trigger=trigger)

    def state(self):
        if self.fail_state:
            raise ConnectionError("database down")
        return self.requested, self.version

    def clear(self, seen):
        self.cleared.append(seen)
        if self.requested is not None and self.requested <= seen:
            self.requested = None

    def sync(self):
        if self.lock_busy:
            return None
        self.synced += 1
        return {"uploads": "ok", "transcripts": "ok"}

    def heartbeat(self):
        self.beats += 1

    def aof(self):
        self.aof_rewrites.append(self.clock.now)
        return True

    def journal(self, *, prune_now):
        self.journal_ticks.append(prune_now)


def _service(interval: float = 3600) -> tuple[Maintenance, _Fakes, _Clock]:
    clock = _Clock()
    fakes = _Fakes(clock)
    service = Maintenance(
        interval=interval,
        poll=30,
        retry=300,
        clock=clock,
        run=fakes.run,
        state=fakes.state,
        clear_request=fakes.clear,
        sync_lifecycle=fakes.sync,
        heartbeat=fakes.heartbeat,
        aof_rewrite=fakes.aof,
        journal=fakes.journal,
    )
    return service, fakes, clock


# ---- scheduling -------------------------------------------------------------------------
@pytest.mark.unit
def test_first_run_at_start_then_every_interval():
    service, fakes, clock = _service(interval=3600)
    assert service.tick() == "schedule"
    clock.now += 30
    assert service.tick() is None
    clock.now += 3600
    assert service.tick() == "schedule"
    assert fakes.runs == ["schedule", "schedule"]
    assert fakes.synced == 0  # the runs reconciled the lifecycle themselves


@pytest.mark.unit
def test_requested_run_runs_at_the_next_poll_and_is_cleared():
    service, fakes, clock = _service()
    service.tick()
    clock.now += 30
    fakes.requested = T0 + timedelta(minutes=1)
    assert service.tick() == "manual"
    assert fakes.cleared == [T0 + timedelta(minutes=1)] and fakes.requested is None
    # The manual run also counts as the scheduled one.
    clock.now += 3000
    assert service.tick() is None
    assert fakes.runs == ["schedule", "manual"]


@pytest.mark.unit
def test_busy_lock_skips_and_retries_at_the_next_poll():
    service, fakes, clock = _service()
    fakes.lock_busy = True
    fakes.requested = T0
    assert service.tick() is None
    assert fakes.cleared == [] and fakes.requested == T0  # the request stays
    fakes.lock_busy = False
    clock.now += 30
    assert service.tick() == "manual"
    assert fakes.cleared == [T0]


@pytest.mark.unit
def test_settings_change_reconciles_the_lifecycle_between_runs():
    service, fakes, clock = _service()
    service.tick()  # scheduled run: lifecycle reconciled for version T0
    clock.now += 30
    assert service.tick() is None and fakes.synced == 0

    fakes.version = T0 + timedelta(minutes=5)  # an admin changed a period
    clock.now += 30
    assert service.tick() == "lifecycle"
    assert fakes.synced == 1 and fakes.runs == ["schedule"]
    clock.now += 30
    assert service.tick() is None and fakes.synced == 1  # once per change

    # A run holding the lock: retried at the next poll.
    fakes.version = T0 + timedelta(minutes=9)
    fakes.lock_busy = True
    clock.now += 30
    assert service.tick() is None
    fakes.lock_busy = False
    clock.now += 30
    assert service.tick() == "lifecycle" and fakes.synced == 2


@pytest.mark.unit
def test_failure_backs_off_and_the_loop_survives():
    service, fakes, clock = _service()
    fakes.fail_state = True
    calls = []

    def stop_after_two_polls(timeout=None):
        calls.append(clock.now)
        if len(calls) == 2:
            service.stop.set()
        return service.stop.is_set()

    service.stop.wait = stop_after_two_polls  # type: ignore[method-assign]
    service.serve()  # the exception is logged, not raised
    assert service.not_before == clock.now + 300
    fakes.fail_state = False
    assert service.tick() is None  # still backing off
    clock.now += 301
    assert service.tick() == "schedule"


@pytest.mark.unit
def test_stop_ends_a_run_between_items_and_the_loop():
    service, fakes, clock = _service()
    seen = []

    def run(*, trigger, should_stop):
        seen.append(should_stop())
        service.stop.set()  # SIGTERM arrives during the run
        seen.append(should_stop())
        return SimpleNamespace(trigger=trigger)

    service._run = run
    thread = threading.Thread(target=service.serve)
    thread.start()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert seen == [False, True]


@pytest.mark.unit
def test_heartbeat_on_every_poll_but_throttled_within_a_run():
    service, fakes, clock = _service()
    service.tick()
    assert fakes.beats == 1
    for _ in range(100):
        service.should_stop()  # many items within the same seconds
    assert fakes.beats == 1
    clock.now += 11
    service.should_stop()
    assert fakes.beats == 2


# ---- Redis append-only file (T87-17) -----------------------------------------------------
@pytest.mark.unit
def test_redis_aof_is_rewritten_at_start_and_then_daily():
    service, fakes, clock = _service()
    service.tick()
    assert fakes.aof_rewrites == [1000.0]
    clock.now += 3600
    service.tick()
    assert len(fakes.aof_rewrites) == 1
    clock.now += 86400
    service.tick()
    assert len(fakes.aof_rewrites) == 2


@pytest.mark.unit
def test_no_aof_rewrite_while_backing_off():
    service, fakes, clock = _service()
    service.not_before = clock.now + 300  # after a failed poll
    assert service.tick() is None
    assert fakes.aof_rewrites == []
    clock.now += 300
    service.tick()
    assert len(fakes.aof_rewrites) == 1


@pytest.mark.unit
def test_aof_rewrite_failure_is_logged_not_raised(monkeypatch):
    from redis.exceptions import ResponseError

    from app import maintenance, redis_client

    class _Redis:
        def bgrewriteaof(self):
            raise ResponseError("Background append only file rewriting already in progress")

    monkeypatch.setattr(redis_client, "sync_ratelimit_redis", lambda: _Redis())
    assert maintenance.rewrite_redis_aof() is False


def test_aof_rewrite_against_redis():
    from app.maintenance import rewrite_redis_aof

    assert rewrite_redis_aof() is True


# ---- erasure journal (T87-16) -------------------------------------------------------------
@pytest.mark.unit
def test_erasure_journal_is_mirrored_every_poll_and_pruned_daily():
    service, fakes, clock = _service()
    service.tick()  # right after the start: also prune (a restore shows here)
    clock.now += 30
    service.tick()
    clock.now += 3600
    service.tick()
    assert fakes.journal_ticks == [True, False, False]
    clock.now += 86400
    service.tick()
    assert fakes.journal_ticks[-1] is True


@pytest.mark.unit
def test_no_journal_work_while_backing_off():
    service, fakes, clock = _service()
    service.not_before = clock.now + 300
    assert service.tick() is None
    assert fakes.journal_ticks == []


@pytest.mark.unit
def test_journal_failure_never_stops_the_loop(monkeypatch):
    from app.privacy import journal

    def boom(*args, **kwargs):
        raise ConnectionError("database down")

    monkeypatch.setattr(journal, "mirror", boom)
    monkeypatch.setattr(journal, "prune", boom)
    journal.maintenance_tick(prune_now=True)  # logged, not raised


# ---- healthcheck ------------------------------------------------------------------------
@pytest.mark.unit
def test_healthcheck_reads_the_heartbeat_age(tmp_path, monkeypatch):
    beat = tmp_path / "beat"
    monkeypatch.setattr(maintenance, "HEARTBEAT_FILE", beat)
    assert maintenance.main(["--healthcheck"]) == 1  # never touched
    maintenance.touch_heartbeat()
    assert maintenance.main(["--healthcheck"]) == 0
    old = beat.stat().st_mtime - maintenance.HEARTBEAT_MAX_AGE_SECONDS - 60
    os.utime(beat, (old, old))
    assert maintenance.healthcheck() == 1
    assert maintenance.main(["--bogus"]) == 2


@pytest.mark.unit
def test_healthcheck_imports_neither_settings_nor_the_database():
    # Runs every minute in the container: it must not need the database, secrets
    # or a valid configuration.
    code = (
        "import sys, app.maintenance; "
        "print(sorted(m for m in ('app.config', 'app.db', 'sqlalchemy') if m in sys.modules))"
    )
    out = subprocess.run(  # noqa: S603 — fixed interpreter and arguments  # nosec B603
        [sys.executable, "-c", code],
        cwd=_ROOT / "backend",
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "APP_SECRET_KEY": ""},  # nosec B105  # empty on purpose (import check)
    )
    assert out.stdout.strip() == "[]"


# ---- wiring to the real engine -----------------------------------------------------------
def test_default_loop_runs_the_engine_and_serves_requests(create_user):
    from sqlalchemy import select

    from app.db import SyncSessionLocal
    from app.models import RetentionRun, RuntimeSettings

    clock = _Clock()
    service = Maintenance(clock=clock, heartbeat=lambda: None)
    assert service.tick() == "schedule"
    with SyncSessionLocal() as db:
        db.get(RuntimeSettings, 1).retention_run_requested_at = datetime.now(UTC)
        db.commit()
    clock.now += 30
    assert service.tick() == "manual"
    with SyncSessionLocal() as db:
        triggers = list(
            db.execute(select(RetentionRun.trigger).order_by(RetentionRun.started_at)).scalars()
        )
        assert db.get(RuntimeSettings, 1).retention_run_requested_at is None
    assert triggers == ["schedule", "manual"]


# ---- compose ------------------------------------------------------------------------------
def _compose() -> dict:
    return yaml.safe_load((_ROOT / "docker-compose.yml").read_text())["services"]


@pytest.mark.unit
def test_compose_runs_the_maintenance_service_from_the_api_image():
    services = _compose()
    svc = services["maintenance"]
    assert svc["command"] == ["python", "-m", "app.maintenance"]
    assert svc["image"] == services["api"]["image"]
    # No profile: it runs with the cpu and the gpu worker alike.
    assert "profiles" not in svc
    # Data plane only: Postgres, Redis and MinIO; no internet, no host ports.
    assert svc["networks"] == ["data"] and "ports" not in svc
    assert svc["read_only"] is True and svc["cap_drop"] == ["ALL"]
    assert svc["tmpfs"] == ["/tmp"]  # noqa: S108 — the heartbeat lives on this tmpfs  # nosec B108
    # The image's HEALTHCHECK probes the API port; this one checks the heartbeat.
    assert svc["healthcheck"]["test"] == ["CMD", "python", "-m", "app.maintenance", "--healthcheck"]
    assert svc["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert svc["depends_on"]["minio-init"]["condition"] == "service_completed_successfully"
    # The same settings as the API (retention, buckets, task time limit) without
    # the SMTP password (it sends no mail), the update check (only the API runs
    # it) and the legal links' lock (only the API links them), plus the erasure
    # journal file on its own volume, outside pgdata (T87-16).
    env = dict(svc["environment"])
    assert env.pop("ERASURE_JOURNAL_DIR") == "/var/lib/skriptor/journal"
    api_env = dict(services["api"]["environment"])
    assert api_env.pop("SMTP_PASSWORD") == "${SMTP_PASSWORD:-}"
    assert api_env.pop("UPDATE_CHECK") == "${UPDATE_CHECK:-false}"
    assert api_env.pop("UPDATE_CHECK_REPO") == "${UPDATE_CHECK_REPO:-nilsmodel/skriptor}"
    assert api_env.pop("LEGAL_LINKS_LOCKED") == "${LEGAL_LINKS_LOCKED:-false}"
    # Like the API it connects as the least-privilege role when one is configured
    # (POSTGRES_APP_USER, app/db_roles.py); migrate stays the owner.
    runtime_user = "${POSTGRES_APP_USER:-${POSTGRES_USER:-whisperx}}"
    assert env.pop("POSTGRES_USER") == api_env.pop("POSTGRES_USER") == runtime_user
    migrate_env = dict(services["migrate"]["environment"])
    assert migrate_env.pop("POSTGRES_USER") == "${POSTGRES_USER:-whisperx}"
    assert env == api_env == migrate_env
    assert "ERASURE_JOURNAL_DIR" not in services["api"]["environment"]
    assert svc["volumes"] == ["erasurejournal:/var/lib/skriptor/journal"]
    # Only the secrets it needs: no OIDC client secret, no bootstrap password; the
    # database password is that of POSTGRES_USER above, MinIO the bucket-scoped
    # service user (tests/test_minio_service_user.py).
    assert [s for s in svc["secrets"] if isinstance(s, dict)] == [
        {"source": "postgres_app_password", "target": "postgres_password"},
        {"source": "minio_app_access_key", "target": "minio_access_key"},
        {"source": "minio_app_secret_key", "target": "minio_secret_key"},
    ]
    assert {s for s in svc["secrets"] if isinstance(s, str)} == {
        "app_secret_key",
        "redis_password",
    }
    assert "MAINTENANCE_MEM_LIMIT" in svc["deploy"]["resources"]["limits"]["memory"]


@pytest.mark.unit
def test_minio_init_no_longer_sets_lifecycle_rules():
    # The app owns the bucket lifecycle (decision D11); rules from minio-init would
    # delete regardless of the retention mode and the configured periods.
    command = "\n".join(_compose()["minio-init"]["command"])
    assert "ilm" not in command
    assert "mc mb --ignore-existing" in command


@pytest.mark.unit
@pytest.mark.parametrize("name", ["RETENTION_INTERVAL_SECONDS", "RETENTION_BATCH_SIZE"])
def test_compose_passes_the_maintenance_settings_with_the_code_default(name):
    from app.config import Settings

    services = _compose()
    for service in ("api", "migrate", "worker", "worker-gpu", "maintenance"):
        value = services[service]["environment"][name]
        match = re.fullmatch(r"\$\{" + name + r":-(.*)\}", value)
        assert match, f"{service}: {name}={value!r}"
        assert match.group(1) == str(Settings.model_fields[name.lower()].default)
