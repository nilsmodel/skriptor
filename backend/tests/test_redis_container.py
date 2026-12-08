"""Redis from docker-compose.yml runs as the image's ``redis`` user, not as root.

The compose command wraps Redis in ``sh -c`` to read the password secret. The
image's ``docker-entrypoint.sh`` only hands ``/data`` to ``redis`` and drops
root when its first argument is ``redis-server``, so the shell must exec the
entrypoint rather than ``redis-server`` itself (static guard:
tests/test_compose_hardening.py). The runtime test below starts the pinned image
with the service's command, capabilities and read-only rootfs.
"""

from __future__ import annotations

import io
import pathlib
import re
import shlex
import tarfile
import time

import pytest
import yaml
from docker.errors import APIError

_REPO = pathlib.Path(__file__).resolve().parents[2]
_SERVICE = yaml.safe_load((_REPO / "docker-compose.yml").read_text())["services"]["redis"]
_CONF_DIR = "/usr/local/etc/redis"
_PASSWORD = "redis-user-test-pw"  # noqa: S105 — throwaway container credential  # nosec B105


def _compose_command() -> list[str]:
    """The service's command as Compose hands it to the image entrypoint."""
    cmd = _SERVICE["command"]
    argv = shlex.split(cmd) if isinstance(cmd, str) else list(cmd)
    return [arg.replace("$$", "$") for arg in argv]  # '$$' is Compose's escaped '$'


@pytest.mark.unit
def test_compose_keeps_the_image_entrypoint_and_user():
    # The entrypoint has to start as root: it chowns /data, then drops to redis.
    assert "entrypoint" not in _SERVICE
    assert "user" not in _SERVICE


# ---------------------------------------------------------------------------
# Runtime check against the pinned image (needs Docker).
# ---------------------------------------------------------------------------
def _tar(name: str, data: bytes) -> bytes:
    """One file as Compose mounts it (root-owned, mode 0644)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo(name)
        info.size, info.mode = len(data), 0o644
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _cli(container, *args: str) -> str:
    _, out = container.exec_run(["redis-cli", "--no-auth-warning", "-a", _PASSWORD, *args])
    return out.decode().strip()


def _start(client, volumes: dict[str, str], started: list, **kwargs):
    # redis.conf and the secret live on their own volumes: Docker refuses to copy
    # files into a read-only rootfs, but not into a volume mounted on it.
    container = client.containers.create(
        _SERVICE["image"],
        volumes={name: {"bind": path, "mode": "rw"} for path, name in volumes.items()},
        security_opt=_SERVICE["security_opt"],
        **kwargs,
    )
    started.append(container)
    container.put_archive(
        _CONF_DIR, _tar("redis.conf", (_REPO / "redis" / "redis.conf").read_bytes())
    )
    container.put_archive("/run/secrets", _tar("redis_password", _PASSWORD.encode()))
    container.start()
    deadline = time.monotonic() + 30
    while True:
        try:
            if _cli(container, "ping") == "PONG":
                return container
        except APIError:  # the container is not running (any more)
            pass
        container.reload()
        if container.status == "exited" or time.monotonic() > deadline:
            pytest.fail(f"redis did not come up:\n{container.logs().decode()}")
        time.sleep(0.2)


def test_redis_runs_as_redis_user_and_takes_over_root_owned_data():
    from testcontainers.core.docker_client import DockerClient

    client = DockerClient().client
    volumes = {path: client.volumes.create().name for path in ("/data", _CONF_DIR, "/run/secrets")}
    started: list = []
    try:
        # What 0.2.0 left behind: Redis ran as root with Docker's default
        # capabilities and wrote root-owned 0600 files (umask 0077 for `sh`).
        old = f"exec redis-server {_CONF_DIR}/redis.conf --requirepass {_PASSWORD}"
        legacy = _start(client, volumes, started, command=["sh", "-c", old])
        assert _cli(legacy, "SET", "carried", "over") == "OK"
        assert legacy.exec_run(["find", "/data", "-user", "root", "-type", "f"]).output
        legacy.stop(timeout=10)  # SIGTERM: Redis flushes the AOF and saves before exiting

        redis = _start(
            client,
            volumes,
            started,
            command=_compose_command(),
            cap_drop=_SERVICE["cap_drop"],
            cap_add=_SERVICE["cap_add"],
            read_only=_SERVICE["read_only"],
        )
        status = redis.exec_run(["cat", "/proc/1/status"]).output.decode()
        field = dict(re.findall(r"^(\w+):[ \t]*(.*)$", status, re.M))
        assert field["Name"] == "redis-server"
        assert set(field["Uid"].split()) == {"999"}  # the image's redis user
        assert "0" not in field["Gid"].split() and field["Groups"] == ""
        assert int(field["CapEff"], 16) == 0
        # The entrypoint handed the root-owned files to redis; nothing is left behind.
        assert redis.exec_run(["find", "/data", "!", "-user", "redis"]).output == b""
        assert _cli(redis, "GET", "carried") == "over"
        assert _cli(redis, "SET", "written", "after") == "OK"
        assert "NOAUTH" in redis.exec_run(["redis-cli", "ping"]).output.decode()
    finally:
        for container in started:
            container.remove(force=True)
        for name in volumes.values():
            client.volumes.get(name).remove(force=True)
