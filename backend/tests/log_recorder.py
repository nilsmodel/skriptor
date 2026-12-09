"""A stand-in for a module's structlog logger: it records every call as
(level, event, fields), so a test can check what was logged and with which
fields (for instance that only an exception's type went into a log line)."""

from __future__ import annotations

from typing import Any


class LogRecorder:
    """Replaces a module's ``log`` and records every call in ``calls``."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def __getattr__(self, level: str):
        return lambda event, **kw: self.calls.append((level, event, kw))


def record_log(monkeypatch, module) -> LogRecorder:
    """Swap ``module.log`` for a recorder until the test ends."""
    recorder = LogRecorder()
    monkeypatch.setattr(module, "log", recorder)
    return recorder
