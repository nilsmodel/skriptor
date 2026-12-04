"""Compose builds Skriptor's own images and never pulls them.

`skriptor/*` resolves to docker.io/skriptor, a namespace this project does not
own. Without `pull_policy: build`, `docker compose pull` (and `up` whenever the
image is missing locally) would fetch an image of that name from there and run
it with the stack's secrets.
"""

from __future__ import annotations

import pathlib

import pytest
import yaml

pytestmark = pytest.mark.unit

_COMPOSE = pathlib.Path(__file__).resolve().parents[2] / "docker-compose.yml"
_SERVICES: dict[str, dict] = yaml.safe_load(_COMPOSE.read_text(encoding="utf-8"))["services"]
# Built without an image name: Compose names the image after the project and has
# nothing to pull. No pull_policy on purpose: `up` without --build keeps the built
# Keycloak, so a raised version (irreversible schema migration) needs --build.
_UNNAMED = {"keycloak"}
_OWN = sorted(
    name
    for name, service in _SERVICES.items()
    if name not in _UNNAMED and ("build" in service or "skriptor/" in str(service.get("image", "")))
)


def test_own_images_are_selected():
    # Guards the parametrised test against an empty or partial selection.
    assert {
        "api",
        "migrate",
        "maintenance",
        "worker",
        "worker-gpu",
        "frontend",
        "pg-backup",
    } <= set(_OWN)


@pytest.mark.parametrize("name", _OWN)
def test_own_images_are_built_never_pulled(name):
    service = _SERVICES[name]
    assert "build" in service, f"{name}: a skriptor/* image without build: would be pulled"
    assert service.get("pull_policy") == "build", f"{name}: needs pull_policy: build"


@pytest.mark.parametrize("name", sorted(_UNNAMED))
def test_unnamed_builds_have_no_image_to_pull(name):
    service = _SERVICES[name]
    assert "build" in service and "image" not in service
    assert "pull_policy" not in service
