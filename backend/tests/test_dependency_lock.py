"""Dependency lock — the api image installs requirements.lock with --require-hashes.

Every direct pin in pyproject.toml must appear in the lock at the same version,
every locked package must carry hashes, and the lock may hold nothing else.
Regenerate with ``make lock``.
"""

from __future__ import annotations

import pathlib
import re
import tomllib

import pytest

pytestmark = pytest.mark.unit

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_LOCK = (_ROOT / "requirements.lock").read_text().splitlines()
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;\\]+)")
# What `uv pip compile --generate-hashes` writes: comments, pins (optionally with a
# marker) and hash lines. pip would obey anything else, e.g. an --index-url line.
_LOCK_LINE = re.compile(
    r"#.*|    #.*|[a-z0-9][a-z0-9._-]*==[^ ;\\]+( ; .+)? \\|    --hash=sha256:[0-9a-f]{64}( \\)?"
)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _locked() -> dict[str, str]:
    return {_norm(m[1]): m[2] for line in _LOCK if (m := _PIN.match(line))}


def test_every_direct_dependency_is_locked_at_its_pin():
    deps = tomllib.loads((_ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    locked = _locked()
    for dep in deps:
        m = _PIN.match(dep)
        assert m, f"{dep!r}: base dependencies must be pinned with =="
        assert locked.get(_norm(m[1])) == m[2], f"{dep} not in requirements.lock: run make lock"


def test_every_locked_package_is_hashed():
    for i, line in enumerate(_LOCK):
        if _PIN.match(line):
            assert _LOCK[i + 1].lstrip().startswith("--hash=sha256:"), f"{line!r} has no hash"


def test_lock_holds_only_pins_hashes_and_comments():
    unexpected = [line for line in _LOCK if line and not _LOCK_LINE.fullmatch(line)]
    assert not unexpected, f"unexpected lines in requirements.lock: {unexpected}"


def test_api_image_installs_the_lock_with_hashes():
    dockerfile = (_ROOT / "Dockerfile").read_text()
    assert re.search(r"pip install --require-hashes .*-r requirements\.lock", dockerfile)


def test_kombu_accepts_the_pinned_redis_client():
    # kombu >= 5.7 rejects redis-py < 6.1 when the worker opens its broker channel
    # (VersionMismatch: crash loop). The GPU image resolves the base deps from
    # pyproject.toml without the lock, so kombu is pinned there; Celery is faked in
    # the other tests, so only this test opens a real kombu redis channel.
    from kombu import Connection
    from kombu.exceptions import VersionMismatch

    with Connection("redis://127.0.0.1:9/0") as conn:  # nothing listens: the ping fails
        with pytest.raises(Exception) as exc:
            conn.channel()
    assert not isinstance(exc.value, VersionMismatch), exc.value
