"""Dependency lock — the api image installs requirements.lock with --require-hashes.

Every direct pin in pyproject.toml must appear in the lock at the same version,
every locked package must carry hashes, and the lock may hold nothing else.
Regenerate with ``make lock``. The workers' ML stack: the GPU lock mirrors the
[worker] extra, and both worker images install whisperx without its torch pins.
"""

from __future__ import annotations

import pathlib
import re
import tomllib

import pytest
import yaml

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


def _worker_extra() -> list[str]:
    return tomllib.loads((_ROOT / "pyproject.toml").read_text())["project"][
        "optional-dependencies"
    ]["worker"]


@pytest.mark.parametrize("dockerfile", ["Dockerfile", "Dockerfile.gpu"])
def test_worker_images_install_the_worker_whisperx_without_deps(dockerfile):
    # whisperx 3.8.7rc1 pins torch~=2.8.0 (and torchaudio, torchvision, torchcodec to
    # match): resolved, it would replace the worker's torch. Both images install it
    # with --no-deps, the GPU image outside its lock.
    pin = next(d for d in _worker_extra() if (m := _PIN.match(d)) and _norm(m[1]) == "whisperx")
    text = (_ROOT / dockerfile).read_text()
    assert f"pip install --no-deps {pin} " in text, f"{dockerfile} must install {pin}"


# The torch stack: TORCH_SPEC in the CPU worker, the NGC base (+ torchaudio) in the GPU
# worker. whisperx's own pins on these are what --no-deps leaves out.
_TORCH_STACK = {"torch", "torchaudio", "torchvision", "torchcodec", "triton"}


def _cpu_worker_steps() -> list[str]:
    """RUN/ARG instructions of the worker stage, continuation lines joined."""
    steps, current = [], ""
    for line in (_ROOT / "Dockerfile").read_text().splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or (not stripped and not current):
            continue
        if stripped.endswith("\\"):
            current += stripped[:-1] + " "
            continue
        steps.append(current + stripped)
        current = ""
    start = steps.index("FROM base AS worker")
    return steps[start + 1 :]


def _cpu_worker_arg(name: str) -> str:
    (arg,) = [s for s in _cpu_worker_steps() if s.startswith(f"ARG {name}=")]
    return arg.split("=", 1)[1].strip('"')


def test_worker_extra_leaves_the_torch_stack_to_the_images():
    # A pin here would contradict TORCH_SPEC (CPU) or the NGC torch (GPU), and for a
    # plain `pip install ".[worker]"` also whisperx's own pins.
    names = {_norm(m[1]) for d in _worker_extra() if (m := _PIN.match(d))}
    assert not names & _TORCH_STACK


def test_cpu_worker_never_resolves_the_whisperx_metadata():
    # Neither the whole extra nor whisperx without --no-deps: either would let pip
    # resolve torch~=2.8.0 (against the TORCH_SPEC constraints: a failed build).
    for step in _cpu_worker_steps():
        assert '".[worker]"' not in step and "'.[worker]'" not in step, step
        for m in re.finditer(r"pip install ([^&|;]*)", step):
            if "whisperx==" in m[1]:
                assert "--no-deps" in m[1], step


def test_cpu_worker_torch_spec_is_pinned_and_matches_compose():
    # CI builds and scans the worker with the Dockerfile's defaults, compose builds it
    # with its own args: both must be the same torch stack.
    spec = _cpu_worker_arg("TORCH_SPEC").split()
    pins = dict(s.split("==") for s in spec)
    assert set(pins) == {"torch", "torchaudio", "torchcodec"}, spec
    assert all(pins.values()), spec
    worker = yaml.safe_load((_ROOT.parent / "docker-compose.yml").read_text())["services"]["worker"]
    args = worker["build"]["args"]
    assert args["TORCH_SPEC"] == _cpu_worker_arg("TORCH_SPEC")
    assert args["TORCH_INDEX_URL"] == _cpu_worker_arg("TORCH_INDEX_URL")


def test_cpu_worker_installs_the_torch_spec_as_constraints():
    steps = _cpu_worker_steps()
    # Only the TORCH_SPEC wheels come from the variant index; torch's own
    # dependencies come from PyPI with the ML step (the index's copies lag behind).
    assert any(
        'pip install --no-deps --index-url "${TORCH_INDEX_URL}" ${TORCH_SPEC}' in s for s in steps
    )
    (ml,) = [s for s in steps if "pip install --no-deps whisperx==" in s]
    assert "printf '%s\\n' ${TORCH_SPEC} > /tmp/torch.txt" in ml
    assert re.search(r"pip install -r /tmp/worker\.txt -c /tmp/torch\.txt", ml)


def _pip_check_filter() -> re.Pattern[str]:
    (step,) = [s for s in _cpu_worker_steps() if "pip check" in s]
    return re.compile(re.search(r"grep -vE '([^']+)'", step)[1])


@pytest.mark.parametrize(
    "line",
    [
        "No broken requirements found.",
        "whisperx 3.8.7rc1 has requirement torch~=2.8.0, but you have torch 2.15.0+cpu.",
        "whisperx 3.8.7rc1 has requirement torchaudio~=2.8.0, but you have torchaudio 2.11.1.",
        'whisperx 3.8.7rc1 has requirement torchcodec<0.8.0,>=0.6.0; (sys_platform == "linux"'
        ' and platform_machine == "x86_64") or sys_platform == "darwin" or sys_platform =='
        ' "win32", but you have torchcodec 0.17.0+cpu.',
        "whisperx 3.8.7rc1 requires torchvision, which is not installed.",
        "whisperx 3.8.7rc1 requires triton, which is not installed.",
    ],
)
def test_cpu_worker_pip_check_accepts_only_the_replaced_torch_pins(line):
    assert _pip_check_filter().search(line)


@pytest.mark.parametrize(
    "line",
    [
        # whisperx gained a dependency the [worker] extra lacks
        "whisperx 3.9.0 requires librosa, which is not installed.",
        "whisperx 3.8.7rc1 requires nltk, which is not installed.",
        "whisperx 3.8.7rc1 has requirement torchmetrics>=2, but you have torchmetrics 1.9.0.",
        # anything else that does not fit together
        "pyannote-audio 4.0.7 has requirement torch>=2.8.0, but you have torch 2.7.0.",
        "pyannote-audio 4.0.7 requires torchcodec, which is not installed.",
        "faster-whisper 1.2.1 has requirement ctranslate2<5,>=4.0, but you have ctranslate2 5.0.0.",
    ],
)
def test_cpu_worker_pip_check_fails_on_anything_else(line):
    assert not _pip_check_filter().search(line)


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


# ---- hashed locks of tools: CI installs nothing without hashes ---------------------
def _pins(lines: list[str]) -> dict[str, str]:
    return {_norm(m[1]): m[2] for line in lines if (m := _PIN.match(line))}


def _assert_hashed_pins_only(name: str, lines: list[str]) -> None:
    unexpected = [line for line in lines if line and not _LOCK_LINE.fullmatch(line)]
    assert not unexpected, f"unexpected lines in {name}: {unexpected}"
    for i, line in enumerate(lines):
        if _PIN.match(line):
            assert lines[i + 1].lstrip().startswith("--hash=sha256:"), f"{line!r} has no hash"


_DEV_LOCK = (_ROOT / "requirements-dev.lock").read_text().splitlines()


def test_dev_lock_is_the_base_lock_plus_the_pinned_dev_tools():
    _assert_hashed_pins_only("requirements-dev.lock", _DEV_LOCK)
    dev = _pins(_DEV_LOCK)
    # The tests run on exactly the versions the api image ships.
    assert dev.items() >= _locked().items(), "requirements-dev.lock is stale: run make lock"
    extra = tomllib.loads((_ROOT / "pyproject.toml").read_text())["project"][
        "optional-dependencies"
    ]["dev"]
    for dep in extra:
        m = _PIN.match(dep)
        assert m, f"{dep!r}: dev dependencies must be pinned with =="
        assert dev.get(_norm(m[1])) == m[2], f"{dep} not in requirements-dev.lock: run make lock"


_CI_TOOLS = _ROOT.parent / "ci"


@pytest.mark.parametrize(
    "source", sorted(_CI_TOOLS.glob("requirements-*.in")), ids=lambda p: p.name
)
def test_ci_tool_lock_pins_its_tools_with_hashes(source):
    lock = source.with_suffix(".txt")
    lines = lock.read_text().splitlines()
    _assert_hashed_pins_only(lock.name, lines)
    pins = _pins(lines)
    for req in source.read_text().splitlines():
        if req and not req.startswith("#"):
            m = _PIN.match(req)
            assert m, f"{req!r}: CI tools must be pinned with =="
            assert pins.get(_norm(m[1])) == m[2], f"{req} not in {lock.name}: run make lock-ci"
