"""Container hardening in docker-compose.yml (docs/OPERATIONS.md "Container hardening").

Every service drops all capabilities and gets back only what its root entrypoint needs,
runs read-only where the image allows, and long-running services carry a PID limit.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess  # nosec B404  # test harness: fixed argv lists, no shell

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]
SERVICES = yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))["services"]

# Only images that start as root need capabilities, and only until they step down:
# caddy's binary carries cap_net_bind_service (exec fails without it); the postgres
# and redis entrypoints check/chown their 0700 data dirs and switch user; pg-backup
# writes ./backups, which may belong to the operator, and reads the erasure journal
# (uid 10001, 0640). Everything else gets none.
_PG_ENTRYPOINT = ["CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"]
CAP_ADD = {
    "caddy": ["NET_BIND_SERVICE"],
    "postgres": _PG_ENTRYPOINT,
    "keycloak-db": _PG_ENTRYPOINT,
    "redis": ["CHOWN", "DAC_OVERRIDE", "SETGID", "SETUID"],
    "pg-backup": ["DAC_OVERRIDE"],
}
# Keycloak (start --optimized) is not verified with a read-only rootfs yet.
WRITABLE_ROOTFS = {"keycloak"}
# Read-only by default, with a rollback switch for NVIDIA runtimes that need it.
SWITCHED_READ_ONLY = {"worker-gpu": "${WORKER_GPU_READ_ONLY:-true}"}


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_no_new_privileges_and_minimal_capabilities(name):
    svc = SERVICES[name]
    assert "no-new-privileges:true" in svc.get("security_opt", []), name
    assert svc.get("cap_drop") == ["ALL"], name
    assert sorted(svc.get("cap_add", [])) == CAP_ADD.get(name, []), name


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_read_only_rootfs_where_the_image_allows(name):
    read_only = SERVICES[name].get("read_only")
    if name in WRITABLE_ROOTFS:
        assert not read_only, f"{name}: update WRITABLE_ROOTFS and docs/OPERATIONS.md"
    elif name in SWITCHED_READ_ONLY:
        assert read_only == SWITCHED_READ_ONLY[name]
    else:
        assert read_only is True, name


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_long_running_services_have_a_pid_limit(name):
    svc = SERVICES[name]
    assert svc.get("restart") in {"unless-stopped", "no"}, name
    if svc["restart"] == "no":  # one-shot jobs
        return
    limits = svc.get("deploy", {}).get("resources", {}).get("limits", {})
    assert limits.get("pids"), f"{name} has no deploy.resources.limits.pids"


def test_redis_steps_down_from_root():
    # The image entrypoint switches to the redis user only for `redis-server` as $1.
    assert "exec docker-entrypoint.sh redis-server " in SERVICES["redis"]["command"]


def test_mc_config_lives_on_a_tmpfs():
    # The mc image's HOME (/root, 0550) is not writable without DAC_OVERRIDE.
    svc = SERVICES["minio-init"]
    config_dir = svc["environment"]["MC_CONFIG_DIR"]
    assert any(config_dir.startswith(mount.rstrip("/") + "/") for mount in svc["tmpfs"])


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
@pytest.mark.parametrize(
    ("access_key", "secret_key", "starts"),
    [
        ("minio-user", "minio-secret", True),
        ("", "minio-secret", False),
        ("minio-user", "", False),
        (None, "minio-secret", False),  # unreadable/missing file
    ],
)
def test_minio_refuses_empty_credentials(tmp_path, access_key, secret_key, starts):
    # Empty credentials make MinIO fall back to minioadmin:minioadmin. Run the real
    # command (compose's $$ unescaped) against stub secrets and a stub minio binary.
    script = SERVICES["minio"]["command"][0].replace("$$", "$")
    script = script.replace("/run/secrets/", f"{tmp_path}/")
    for name, value in (("minio_access_key", access_key), ("minio_secret_key", secret_key)):
        if value is not None:
            (tmp_path / name).write_text(value)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "minio"
    stub.write_text('#!/bin/sh\necho "minio started as $MINIO_ROOT_USER"\n')
    stub.chmod(0o755)

    result = subprocess.run(  # nosec B603 B607  # test: sh runs compose's own command with a stub minio
        ["sh", "-c", script],
        env={"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}"},
        capture_output=True,
        text=True,
        timeout=10,
    )

    if starts:
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == f"minio started as {access_key}"
    else:
        assert result.returncode == 1
        assert "minio started" not in result.stdout
        assert "empty or unreadable" in result.stderr
