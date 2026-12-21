"""Release consistency: every place that carries Skriptor's version agrees with pyproject,
and a release archive carries the commit it was made from (backend/app/REVISION)."""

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


def test_backend_version_is_the_package_version():
    # app/version.py is the backend's single source: FastAPI(version=...) and the
    # admin area (GET /api/admin/system) read it.
    from app import version
    from app.main import app

    assert version.VERSION == VERSION
    assert app.version == VERSION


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


def test_security_policy_supports_the_current_release_line():
    # Fixes go to the latest release line only; 0.3.0 shipped with 0.2.x still listed.
    line = ".".join(VERSION.split(".")[:2])
    rows = re.findall(r"^\| (.+?) \| (Yes|No) \|$", _read("SECURITY.md"), re.M)
    assert rows == [(f"{line}.x", "Yes"), (f"< {line}", "No")]


# ---- Build revision (backend/app/REVISION) -------------------------------------------
_SHA = "0123456789abcdef0123456789abcdef01234567"


def test_release_archives_write_the_commit_into_revision():
    # git archive (the owner's deployment, one directory per version) and GitHub's
    # source tarballs substitute $Format:%H$ in files marked export-subst.
    assert "backend/app/REVISION export-subst" in _read(".gitattributes").splitlines()
    content = _read("backend", "app", "REVISION")
    # The placeholder in a git checkout, the commit's SHA in an archive made from it.
    assert content == "$Format:%H$\n" or re.fullmatch(r"[0-9a-f]{40}\n", content), content


def test_the_revision_is_read_from_the_file_next_to_the_module():
    from app import version

    assert version.REVISION_FILE == REPO / "backend" / "app" / "REVISION"
    assert version.REVISION == version.read_revision(version.REVISION_FILE)
    if _read("backend", "app", "REVISION").startswith("$Format:"):
        assert version.REVISION is None  # a git checkout: nothing to show


@pytest.mark.parametrize("content", [_SHA, f"{_SHA}\n", f"  {_SHA}\r\n"])
def test_a_substituted_revision_is_the_full_sha(tmp_path, content):
    from app import version

    path = tmp_path / "REVISION"
    path.write_text(content, encoding="ascii")
    assert version.read_revision(path) == _SHA


@pytest.mark.parametrize(
    "content",
    [
        "$Format:%H$\n",
        "",
        _SHA[:7],
        _SHA + "0",
        _SHA.upper(),
        f"{_SHA} {_SHA}",
        f"{_SHA}\n{_SHA}\n",
        "g" * 40,
        "<script>" + "0" * 32,
    ],
)
def test_anything_but_a_sha_is_no_revision(tmp_path, content):
    from app import version

    path = tmp_path / "REVISION"
    path.write_text(content, encoding="utf-8")
    assert version.read_revision(path) is None


def test_a_missing_or_unreadable_revision_is_none(tmp_path):
    from app import version

    assert version.read_revision(tmp_path / "missing") is None
    assert version.read_revision(tmp_path) is None  # a directory
    binary = tmp_path / "REVISION"
    binary.write_bytes(b"\xff" * 40)
    assert version.read_revision(binary) is None


def test_the_images_get_the_revision_file():
    # Both Dockerfiles copy app/ whole, and .dockerignore leaves REVISION in.
    for dockerfile in ("Dockerfile", "Dockerfile.gpu"):
        assert "COPY app ./app" in _read("backend", dockerfile).splitlines(), dockerfile
    ignored = [
        line.strip()
        for line in _read("backend", ".dockerignore").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert not [p for p in ignored if "REVISION" in p or p in ("app", "app/", "app/*")]
