"""Release consistency: every place that carries Skriptor's version agrees with pyproject."""

from __future__ import annotations

import json
import pathlib
import re
import tomllib

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]


def _read(*parts: str) -> str:
    return REPO.joinpath(*parts).read_text(encoding="utf-8")


VERSION = tomllib.loads(_read("backend", "pyproject.toml"))["project"]["version"]


def test_version_is_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+", VERSION), VERSION


def test_api_reports_the_package_version():
    # The FastAPI(version=...) argument in create_app().
    assert re.findall(r'^\s+version="([^"]*)",$', _read("backend", "app", "main.py"), re.M) == [
        VERSION
    ]


def test_frontend_package_and_lock_carry_the_version():
    pkg = json.loads(_read("frontend", "package.json"))
    lock = json.loads(_read("frontend", "package-lock.json"))
    assert pkg["version"] == VERSION
    assert lock["version"] == VERSION
    assert lock["packages"][""]["version"] == VERSION


def test_compose_images_share_image_tag_defaulting_to_the_version():
    # Every self-built service, and every service reusing such an image, is tagged
    # ${IMAGE_TAG:-<version>}: a new tag per update keeps the previous images for a
    # rollback without rebuild (docs/OPERATIONS.md, "Updates & rollback").
    # The bundled Keycloak is the exception: built from keycloak/Dockerfile without
    # image:, Compose names it after the project and a rollback rebuilds it from the
    # old checkout (same section).
    services = yaml.safe_load(_read("docker-compose.yml"))["services"]
    keycloak = services.pop("keycloak")
    assert "build" in keycloak and "image" not in keycloak
    own = {
        name: svc.get("image", "")
        for name, svc in services.items()
        if "build" in svc or svc.get("image", "").startswith("skriptor/")
    }
    assert {image.partition(":")[0] for image in own.values()} == {
        "skriptor/api",
        "skriptor/worker-cpu",
        "skriptor/worker-gpu",
        "skriptor/frontend",
        "skriptor/backup",
        "skriptor/minio",
    }
    tag = f"${{IMAGE_TAG:-{VERSION}}}"
    assert {name: image for name, image in own.items() if image.partition(":")[2] != tag} == {}


def test_changelog_has_a_section_for_the_version():
    assert re.search(rf"^## \[{re.escape(VERSION)}\]", _read("CHANGELOG.md"), re.M)
