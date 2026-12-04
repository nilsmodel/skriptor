"""HSTS at the edge: this host only by default, includeSubDomains/preload opt-in."""

import pathlib
import re

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]


def _directives(value: str) -> list[str]:
    return [d.strip().lower() for d in value.split(";") if d.strip()]


def _caddy_hsts_default(name: str) -> str:
    text = (REPO / "caddy" / name).read_text()
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip().lower().startswith("strict-transport-security")
    ]
    # Exactly one HSTS header, its value only from HSTS_VALUE (quoted: the value
    # contains ';' and spaces) with a fallback for Caddy run without compose.
    assert len(lines) == 1, lines
    m = re.fullmatch(r'Strict-Transport-Security "\{\$HSTS_VALUE:([^}"]+)\}"', lines[0])
    assert m, lines[0]
    return m.group(1)


def _compose_hsts_default() -> str:
    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text())
    value = compose["services"]["caddy"]["environment"]["HSTS_VALUE"]
    # ':-' rather than '-': an empty HSTS_VALUE in .env must not reach Caddy,
    # which would send an empty (ignored) header instead of the default.
    m = re.fullmatch(r"\$\{HSTS_VALUE:-([^}]+)\}", value)
    assert m, value
    return m.group(1)


@pytest.mark.parametrize("name", ["Caddyfile", "Caddyfile.subpath"])
def test_caddyfile_default_is_host_only_and_matches_compose(name):
    default = _caddy_hsts_default(name)
    assert default == _compose_hsts_default()
    directives = _directives(default)
    assert "includesubdomains" not in directives
    assert "preload" not in directives
    assert any(re.fullmatch(r"max-age=[1-9]\d*", d) for d in directives)


@pytest.mark.parametrize("name", [".env.example", ".env.subpath.example"])
def test_env_examples_leave_the_opt_in_commented_out(name):
    lines = (REPO / name).read_text().splitlines()
    assert not [line for line in lines if re.match(r"\s*HSTS_VALUE\s*=", line)]
    assert any(line.startswith("#HSTS_VALUE=") for line in lines)
