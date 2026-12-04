"""The .env templates and the caddy environment carry no settings without effect.

No service uses `env_file`, so a key from `.env` reaches the stack only where
docker-compose.yml interpolates it (`${KEY...}`). A variable in the caddy
service's `environment:` matters only where a Caddyfile reads it (`{$KEY...}`).
"""

from __future__ import annotations

import pathlib
import re

import pytest

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]
_COMPOSE = REPO.joinpath("docker-compose.yml").read_text(encoding="utf-8")
# Read by docker compose itself instead of being interpolated.
_COMPOSE_OWN = {"COMPOSE_PROFILES"}


def _template_keys(name: str) -> set[str]:
    # Active and commented-out assignments alike: uncommenting one must work too.
    text = REPO.joinpath(name).read_text(encoding="utf-8")
    return set(re.findall(r"^#?([A-Z][A-Z0-9_]*)=", text, re.M))


def _caddy_environment() -> set[str]:
    service = re.search(r"^  caddy:\n((?:(?:    .*)?\n)+?)(?=^  \S)", _COMPOSE, re.M)
    assert service, "caddy service not found in docker-compose.yml"
    env = re.search(r"^    environment:\n((?:      .*\n)+)", service.group(1), re.M)
    assert env, "caddy service has no environment block"
    return set(re.findall(r"^      ([A-Z][A-Z0-9_]*):", env.group(1), re.M))


def _caddyfile_placeholders() -> set[str]:
    read: set[str] = set()
    for path in sorted(REPO.joinpath("caddy").glob("Caddyfile*")):
        code = "\n".join(
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        )
        read |= set(re.findall(r"\{\$([A-Z][A-Z0-9_]*)", code))
    return read


@pytest.mark.parametrize("template", [".env.example", ".env.subpath.example"])
def test_every_template_key_is_used_by_compose(template):
    interpolated = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", _COMPOSE))
    keys = _template_keys(template)
    assert keys, f"no settings found in {template}"
    assert keys - interpolated - _COMPOSE_OWN == set()


def test_every_caddy_variable_is_read_by_a_caddyfile():
    passed = _caddy_environment()
    assert {"APP_HOSTNAME", "BASE_SEG"} <= passed  # the parser found the block
    assert passed - _caddyfile_placeholders() == set()
