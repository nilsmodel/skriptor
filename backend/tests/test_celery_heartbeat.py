"""The worker containers' healthcheck heartbeat and the worker's log setup.

The heartbeat step runs on a real kombu timer here (the consumer's event loop is
simulated by calling the scheduled entry); the file lives in tmp_path."""

from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest
from celery.signals import setup_logging
from celery.utils.imports import symbol_by_name
from celery.worker.consumer.connection import Connection
from kombu.asynchronous.timer import Timer

from app.transcription import celery_app as worker_app
from app.transcription.celery_app import WorkerHeartbeat

pytestmark = pytest.mark.unit


class _LogRecorder:
    """Stands in for a module's structlog logger and records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def __getattr__(self, level: str):
        return lambda event, **kw: self.calls.append((level, event, kw))


class _RecordingTimer(Timer):
    """The consumer's kombu timer, recording what is scheduled repeatedly."""

    def __init__(self) -> None:
        super().__init__()
        self.repeats: list[tuple] = []

    def call_repeatedly(self, secs, fun, args=(), kwargs=None, priority=0):
        self.repeats.append((secs, fun, priority))
        return super().call_repeatedly(secs, fun, args, kwargs, priority)


@pytest.fixture
def heartbeat(tmp_path, monkeypatch):
    path = tmp_path / "worker-heartbeat"
    monkeypatch.setattr(worker_app, "HEARTBEAT_FILE", str(path))
    return path


def _age(path, seconds: float = 3600) -> float:
    old = time.time() - seconds
    os.utime(path, (old, old))
    return old


# ---- touch_heartbeat ------------------------------------------------------------------
def test_touch_creates_the_heartbeat_file(heartbeat):
    assert not heartbeat.exists()
    worker_app.touch_heartbeat()
    assert heartbeat.exists()


def test_touch_refreshes_an_aged_heartbeat(heartbeat):
    heartbeat.touch()
    old = _age(heartbeat)
    worker_app.touch_heartbeat()
    # The healthcheck only compares the age with a limit far below an hour.
    assert heartbeat.stat().st_mtime > old + 3000


def test_unwritable_heartbeat_is_logged_and_the_worker_goes_on(tmp_path, monkeypatch):
    monkeypatch.setattr(worker_app, "HEARTBEAT_FILE", str(tmp_path / "gone" / "heartbeat"))
    log = _LogRecorder()
    monkeypatch.setattr(worker_app, "log", log)
    worker_app.touch_heartbeat()  # must not raise
    assert [(level, event) for level, event, _ in log.calls] == [
        ("warning", "worker_heartbeat_failed")
    ]
    assert "heartbeat" in log.calls[0][2]["error"]


# ---- the consumer step ------------------------------------------------------------------
def test_step_touches_at_start_and_on_every_timer_tick(heartbeat):
    timer = _RecordingTimer()
    parent = SimpleNamespace(timer=timer)
    step = WorkerHeartbeat(parent)
    assert step.tref is None

    step.start(parent)
    assert heartbeat.exists()  # fresh as soon as the broker connection is up
    assert timer.repeats == [(15.0, worker_app.touch_heartbeat, 10)]
    assert len(timer) == 1

    old = _age(heartbeat)
    step.tref()  # what the event loop runs every HEARTBEAT_SECONDS
    assert heartbeat.stat().st_mtime > old + 3000


@pytest.mark.parametrize("method", ["stop", "shutdown"])
def test_lost_connection_or_shutdown_stops_the_ticks(heartbeat, method):
    timer = _RecordingTimer()
    parent = SimpleNamespace(timer=timer)
    step = WorkerHeartbeat(parent)
    step.start(parent)
    entry = step.tref

    getattr(step, method)(parent)

    assert entry.canceled is True  # the timer skips it: the file ages, the check fails
    assert step.tref is None
    getattr(step, method)(parent)  # a second stop (reconnect, then shutdown) is harmless
    assert step.tref is None


def test_stop_before_start_is_harmless(heartbeat):
    parent = SimpleNamespace(timer=_RecordingTimer())
    step = WorkerHeartbeat(parent)
    step.stop(parent)
    assert step.tref is None
    assert not heartbeat.exists()


def test_step_runs_in_the_consumer_after_the_broker_connection():
    assert WorkerHeartbeat in worker_app.celery_app.steps["consumer"]
    # A typo here would only show when a worker starts.
    assert [symbol_by_name(name) for name in WorkerHeartbeat.requires] == [Connection]


# ---- logging --------------------------------------------------------------------------
def test_worker_start_configures_the_apps_log_format(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(worker_app, "configure_logging", lambda: calls.append("configured"))
    # Celery sends this when a worker starts; a connected receiver replaces its own setup.
    setup_logging.send(sender=None, loglevel="INFO", logfile=None, format="", colorize=False)
    assert calls == ["configured"]
