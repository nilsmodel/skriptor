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


_GPU_LOCK = (_ROOT / "requirements-gpu.lock").read_text().splitlines()
# Installed in their own Dockerfile.gpu steps (or part of the NGC base); listing
# them in the --no-deps lock would undo exactly what the lock protects.
_GPU_OWN_STEPS = {"torch", "torchaudio", "torchvision", "ctranslate2", "whisperx", "torchao"}


def _gpu_locked() -> dict[str, str]:
    return {_norm(m[1]): m[2] for line in _GPU_LOCK if (m := _PIN.match(line))}


def test_gpu_lock_is_hashed_and_holds_only_pins_hashes_and_comments():
    unexpected = [line for line in _GPU_LOCK if line and not _LOCK_LINE.fullmatch(line)]
    assert not unexpected, f"unexpected lines in requirements-gpu.lock: {unexpected}"
    for i, line in enumerate(_GPU_LOCK):
        if _PIN.match(line):
            assert _GPU_LOCK[i + 1].lstrip().startswith("--hash=sha256:"), f"{line!r} has no hash"


def test_gpu_lock_leaves_the_torch_stack_to_its_own_steps():
    assert not _gpu_locked().keys() & _GPU_OWN_STEPS


def test_gpu_lock_matches_the_worker_extra():
    # The CPU worker installs pyproject's [worker] extra, the GPU worker the lock:
    # both must run the same ML versions. whisperx and ctranslate2 have own steps.
    extra = tomllib.loads((_ROOT / "pyproject.toml").read_text())["project"][
        "optional-dependencies"
    ]["worker"]
    gpu = _gpu_locked()
    for dep in extra:
        m = _PIN.match(dep)
        assert m, f"{dep!r}: [worker] dependencies must be pinned with =="
        if _norm(m[1]) in _GPU_OWN_STEPS:
            continue
        assert gpu.get(_norm(m[1])) == m[2], f"{dep} differs in requirements-gpu.lock"


def test_gpu_image_installs_the_lock_without_resolving():
    dockerfile = (_ROOT / "Dockerfile.gpu").read_text()
    assert re.search(
        r"pip install --no-deps --require-hashes -r requirements-gpu\.lock", dockerfile
    )


def test_gpu_image_installs_the_worker_whisperx():
    # whisperx has its own --no-deps step in Dockerfile.gpu, outside the lock.
    extra = tomllib.loads((_ROOT / "pyproject.toml").read_text())["project"][
        "optional-dependencies"
    ]["worker"]
    pin = next(d for d in extra if (m := _PIN.match(d)) and _norm(m[1]) == "whisperx")
    dockerfile = (_ROOT / "Dockerfile.gpu").read_text()
    assert f"pip install --no-deps {pin} " in dockerfile, f"Dockerfile.gpu must install {pin}"


def test_kombu_accepts_the_pinned_redis_client():
    # kombu >= 5.7 rejects redis-py < 6.1 when the worker opens its broker channel
    # (VersionMismatch: crash loop), and its Redis transport imports `packaging`, which
    # only kombu's [redis] extra installs (ModuleNotFoundError: crash loop). The GPU
    # image resolves the base deps from pyproject.toml without the lock, so kombu is
    # pinned there with that extra. Only a connection error proves that the transport
    # loaded and accepted the client: any other exception fails the test.
    import redis
    from kombu import Connection

    with Connection("redis://127.0.0.1:9/0") as conn:  # nothing listens: the ping fails
        with pytest.raises(redis.exceptions.ConnectionError):
            conn.channel()


def test_kombu_is_declared_with_its_redis_extra():
    deps = tomllib.loads((_ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    kombu = [d for d in deps if _norm(re.split(r"[\[=]", d)[0]) == "kombu"]
    assert kombu and "[redis]" in kombu[0], f"{kombu}: declare kombu[redis]"
