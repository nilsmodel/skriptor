"""scripts/gen-secrets.sh (`make secrets`) shows a password only in the run that creates
it. The update steps run it on live installations, and what it prints stays in terminal
scrollback and CI logs: a second run names the files of the existing passwords and prints
no secret value. Everything else stays as it was: missing files are added, none is
overwritten, the directory is 0700 and the files are 0644 (docs/OPERATIONS.md, "Secrets").
Each test runs a copy of the script in a fresh temporary layout, never in ./secrets/."""

from __future__ import annotations

import pathlib
import shutil
import subprocess  # nosec B404  # test harness: fixed argv lists, no shell

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(
        shutil.which("bash") is None or shutil.which("openssl") is None,
        reason="needs bash and openssl",
    ),
]

REPO = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "gen-secrets.sh"
# The passwords the script shows after it created them.
SHOWN = ("keycloak_admin_password", "bootstrap_admin_password", "keycloak_demo_password")


@pytest.fixture
def root(tmp_path):
    """The script in scripts/ of an empty layout; it writes ../secrets/ from there."""
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts" / SCRIPT.name)
    return tmp_path


def _run(root: pathlib.Path) -> str:
    done = subprocess.run(  # nosec B603 B607  # test: bash from PATH runs a copy of the repo's script
        ["bash", str(root / "scripts" / SCRIPT.name)],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return done.stdout + done.stderr


def _values(root: pathlib.Path) -> dict[str, str]:
    return {p.name: p.read_text() for p in sorted((root / "secrets").iterdir())}


def _shown(output: str, values: dict[str, str]) -> list[str]:
    """The secrets whose (non-empty) value appears in the output."""
    return sorted(name for name, value in values.items() if value and value in output)


def test_first_run_shows_only_the_passwords_it_created(root):
    out = _run(root)
    values = _values(root)
    assert set(SHOWN) <= set(values)
    assert _shown(out, values) == sorted(SHOWN)
    assert "must change this password on first login" in out


def test_second_run_prints_no_secret_value(root):
    _run(root)
    before = _values(root)
    out = _run(root)
    assert _values(root) == before  # nothing overwritten
    assert _shown(out, before) == []
    for name in SHOWN:  # where the existing ones are, without their values
        assert f"secrets/{name} (not shown)" in out
    assert "must change this password" not in out


def test_a_regenerated_password_is_the_only_one_shown(root):
    """Rotation (docs/RUNBOOKS.md, "Rotating secrets"): move one file aside, run again."""
    _run(root)
    old = _values(root)
    secret = root / "secrets" / "keycloak_demo_password"
    secret.rename(secret.with_name("keycloak_demo_password.old"))
    out = _run(root)
    new = _values(root)
    assert new["keycloak_demo_password"] != old["keycloak_demo_password"]
    assert _shown(out, new) == ["keycloak_demo_password"]


def test_permissions_stay(root):
    _run(root)
    secrets_dir = root / "secrets"
    assert secrets_dir.stat().st_mode & 0o777 == 0o700
    modes = {p.name: p.stat().st_mode & 0o777 for p in secrets_dir.iterdir()}
    assert set(modes.values()) == {0o644}, modes
