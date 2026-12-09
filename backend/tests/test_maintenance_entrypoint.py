"""Entry point of the maintenance service (app/maintenance.py): ``main`` configures
logging, installs the SIGTERM/SIGINT handlers that stop the loop and serves it; an
unwritable heartbeat file never breaks the loop; ``python -m app.maintenance``
exits with the status of ``main``."""

from __future__ import annotations

import runpy
import signal
import sys
import threading

import pytest

from app import maintenance

pytestmark = pytest.mark.unit

_RUNPY_WARNING = "ignore:'app.maintenance' found in sys.modules:RuntimeWarning"


class _Log:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def info(self, event: str, **kw) -> None:
        self.events.append((event, kw))


@pytest.fixture
def wiring(monkeypatch):
    """main() with a recording service, logger, logging setup and signal table: no
    real loop, and the test process keeps its own signal handlers."""
    rec = {"configured": 0, "handlers": {}, "services": [], "log": _Log()}

    class _Service:
        def __init__(self) -> None:
            self.stop = threading.Event()
            self.served = 0
            rec["services"].append(self)

        def serve(self) -> None:
            self.served += 1

    def _configure() -> None:
        rec["configured"] += 1

    monkeypatch.setattr("app.logging_config.configure_logging", _configure)
    monkeypatch.setattr(maintenance, "Maintenance", _Service)
    monkeypatch.setattr(maintenance, "_log", lambda: rec["log"])
    monkeypatch.setattr(maintenance.signal, "signal", rec["handlers"].__setitem__)
    return rec


def test_main_configures_logging_and_serves_the_loop(wiring):
    assert maintenance.main([]) == 0
    (service,) = wiring["services"]
    assert wiring["configured"] == 1
    assert service.served == 1
    assert set(wiring["handlers"]) == {signal.SIGTERM, signal.SIGINT}
    assert not service.stop.is_set()  # serve() returned on its own here


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_sigterm_and_sigint_stop_the_loop(wiring, signum):
    maintenance.main([])
    (service,) = wiring["services"]
    wiring["handlers"][signum](signum, None)
    assert service.stop.is_set()
    assert wiring["log"].events == [("maintenance_stopping", {"signal": signum.name})]


def test_unwritable_heartbeat_is_ignored_and_reads_as_unhealthy(tmp_path, monkeypatch):
    beat = tmp_path / "no-such-dir" / "beat"
    monkeypatch.setattr(maintenance, "HEARTBEAT_FILE", beat)
    maintenance.touch_heartbeat()  # OSError swallowed: the loop goes on
    assert not beat.exists()
    assert maintenance.healthcheck() == 1


@pytest.mark.filterwarnings(_RUNPY_WARNING)
def test_module_run_exits_with_the_healthcheck_status(tmp_path, monkeypatch):
    beat = tmp_path / "beat"
    # The module reads the path at import: a fresh run picks up the variable.
    monkeypatch.setenv("MAINTENANCE_HEARTBEAT_FILE", str(beat))
    monkeypatch.setattr(sys, "argv", ["app.maintenance", "--healthcheck"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("app.maintenance", run_name="__main__")
    assert exc.value.code == 1  # never touched

    beat.touch()
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("app.maintenance", run_name="__main__")
    assert exc.value.code == 0
