"""T87-17: the ML stack's telemetry is off in both workers (compose and code), and
the new privacy settings reach every backend service."""

from __future__ import annotations

import os
import pathlib
import subprocess  # nosec B404  # test harness: fixed argv lists, no shell
import sys

import pytest
import yaml

pytestmark = pytest.mark.unit

_ROOT = pathlib.Path(__file__).resolve().parents[2]
_OPT_OUTS = {
    "PYANNOTE_METRICS_ENABLED": "false",
    "OTEL_SDK_DISABLED": "true",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "DO_NOT_TRACK": "1",
}


def _services() -> dict:
    return yaml.safe_load((_ROOT / "docker-compose.yml").read_text())["services"]


@pytest.mark.parametrize("worker", ["worker", "worker-gpu"])
def test_both_workers_switch_the_telemetry_off(worker):
    env = _services()[worker]["environment"]
    for name, value in _OPT_OUTS.items():
        assert str(env[name]).lower() == value, name


@pytest.mark.parametrize("worker", ["worker", "worker-gpu"])
def test_both_workers_fetch_no_hub_kernels(worker):
    # transformers 5.25.1 (utils/import_utils.py, is_env_variable_true; default YES):
    # Hub kernels are on only for true/1/y/yes/on, case-insensitive, so "NO" is off.
    value = _services()[worker]["environment"]["USE_HUB_KERNELS"]
    assert value == "NO"
    assert value.lower() not in ("true", "1", "y", "yes", "on")


def test_the_package_switches_hub_kernels_off_unless_the_operator_chose():
    code = "import os, app.transcription; print(os.environ['USE_HUB_KERNELS'])"
    for preset, expected in ((None, "NO"), ("YES", "YES")):
        env = {k: v for k, v in os.environ.items() if k != "USE_HUB_KERNELS"}
        if preset is not None:
            env["USE_HUB_KERNELS"] = preset
        out = subprocess.run(  # nosec B603  # test: fixed interpreter and code
            [sys.executable, "-c", code],
            cwd=_ROOT / "backend",
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert out == expected


def test_pyannote_reads_the_switch_as_off():
    # pyannote.audio 4.0.7 (pyannote/audio/telemetry/metrics.py): metrics are on
    # only for "true"/"1" (case-insensitive), so "false" switches them off.
    assert _OPT_OUTS["PYANNOTE_METRICS_ENABLED"].lower() not in ("true", "1")


def test_the_package_sets_the_defaults_before_the_ml_stack_loads():
    """A worker started without compose gets the same defaults; an explicit value wins."""
    env = {k: v for k, v in os.environ.items() if k not in _OPT_OUTS}
    env["DO_NOT_TRACK"] = "0"  # the operator's own choice stays
    code = (
        "import os, app.transcription as t; "
        "print(','.join(os.environ[k] for k in sorted(t.TELEMETRY_OPT_OUTS)))"
    )
    out = subprocess.run(  # nosec B603  # test: fixed interpreter and code
        [sys.executable, "-c", code],
        cwd=_ROOT / "backend",
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    # sorted: DO_NOT_TRACK, HF_HUB_DISABLE_TELEMETRY, OTEL_SDK_DISABLED, PYANNOTE_METRICS_ENABLED
    assert out == "0,1,true,false"


@pytest.mark.parametrize("name", ["AUDIT_TRUNCATE_IP", "NOTIFY_INCLUDE_FILENAME"])
def test_new_settings_reach_api_maintenance_and_workers_with_the_code_default(name):
    services = _services()
    for svc in ("api", "migrate", "maintenance", "worker", "worker-gpu"):
        assert services[svc]["environment"][name] == f"${{{name}:-false}}", svc
    for example in (".env.example", ".env.subpath.example"):
        assert name in (_ROOT / example).read_text(), example
