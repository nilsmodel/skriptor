"""Release consistency: every place that carries Skriptor's version agrees with pyproject."""

from __future__ import annotations

import json
import pathlib
import re
import tomllib

import pytest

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


def test_compose_images_are_tagged_with_the_version():
    # Literal tag, or the default of a ${VAR:-tag} override.
    images = re.findall(
        r"^\s+image: skriptor/([\w-]+):(?:\$\{\w+:-)?([^}\s]+)\}?$",
        _read("docker-compose.yml"),
        re.M,
    )
    assert {name for name, _ in images} == {"api", "worker-cpu", "worker-gpu", "frontend", "backup"}
    assert {tag for _, tag in images} == {VERSION}


def test_changelog_has_a_section_for_the_version():
    assert re.search(rf"^## \[{re.escape(VERSION)}\]", _read("CHANGELOG.md"), re.M)
