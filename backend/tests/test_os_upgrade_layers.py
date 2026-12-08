"""The apt/apk security-upgrade layers are not taken from the build cache forever.

backend/Dockerfile, frontend/Dockerfile, backup/Dockerfile and minio/Dockerfile
upgrade the OS packages of their pinned base image. A cached layer keeps the packages of the day
it was built, so the layer depends on the build argument OS_UPGRADE_CACHE_BUST:
CI sets a new value per run, compose passes the one from .env
(docs/OPERATIONS.md, "Sicherheitsupdates beim Neubau").
"""

from __future__ import annotations

import pathlib

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]
ARG = "OS_UPGRADE_CACHE_BUST"
UPGRADES = {
    "backend/Dockerfile": "apt-get upgrade",
    "frontend/Dockerfile": "apk upgrade",
    "backup/Dockerfile": "apk upgrade",
    "minio/Dockerfile": "apk upgrade",
}


def _instructions(text: str) -> list[str]:
    """Dockerfile instructions with continuation lines joined and comments dropped."""
    out: list[str] = []
    current = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or (not stripped and not current):
            continue
        if stripped.endswith("\\"):
            current += stripped[:-1] + " "
            continue
        out.append(current + stripped)
        current = ""
    return out


@pytest.mark.parametrize(("path", "upgrade"), UPGRADES.items())
def test_upgrade_layer_depends_on_the_cache_bust_arg(path, upgrade):
    steps = _instructions((REPO / path).read_text())
    (run,) = [i for i, s in enumerate(steps) if s.startswith("RUN ") and upgrade in s]
    stage = max(i for i in range(run) if steps[i].startswith("FROM "))
    # Declared in the upgrade's own stage (ARGs are stage-scoped), with a constant
    # default so that local builds without the argument still use the cache.
    assert [s for s in steps[stage:run] if s.startswith(f"ARG {ARG}")] == [f"ARG {ARG}=0"]
    assert "${" + ARG + "}" in steps[run]


def test_compose_passes_the_value_from_env():
    services = yaml.safe_load((REPO / "docker-compose.yml").read_text())["services"]
    covered = set()
    for name, service in services.items():
        if "build" not in service:
            continue
        build = service["build"]
        dockerfile = (
            f"{build['context'].removeprefix('./')}/{build.get('dockerfile', 'Dockerfile')}"
        )
        args = build.get("args", {})
        if dockerfile in UPGRADES:
            # Every `up` rebuilds (pull_policy: build): a value given only once
            # would fall back to the cached layer at the next start.
            assert args.get(ARG) == "${OS_UPGRADE_CACHE_BUST:-0}", name
            covered.add(dockerfile)
        else:
            assert ARG not in args, name  # Dockerfile.gpu, keycloak: no such layer
    assert covered == set(UPGRADES)


def test_ci_builds_the_upgrade_layers_anew_each_run():
    images = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())["jobs"][
        "images"
    ]
    (build,) = [
        s for s in images["steps"] if s.get("uses", "").startswith("docker/build-push-action@")
    ]
    assert build["with"]["build-args"] == (
        f"{ARG}=${{{{ github.run_id }}}}-${{{{ github.run_attempt }}}}"
    )
    contexts = {entry["context"] for entry in images["strategy"]["matrix"]["include"]}
    assert {path.split("/")[0] for path in UPGRADES} <= contexts
