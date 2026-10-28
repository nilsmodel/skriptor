"""Testcontainers run the same Postgres/Redis tags that docker-compose.yml deploys."""

from __future__ import annotations

import pathlib
import re

import pytest

pytestmark = pytest.mark.unit

_TESTS = pathlib.Path(__file__).resolve().parent
_COMPOSE = (_TESTS.parent.parent / "docker-compose.yml").read_text()
_CONFTEST = (_TESTS / "conftest.py").read_text()


@pytest.mark.parametrize(
    ("service", "env"), [("postgres", "TEST_POSTGRES_IMAGE"), ("redis", "TEST_REDIS_IMAGE")]
)
def test_default_test_image_matches_compose(service, env):
    deployed = re.search(rf"^  {service}:\n(?:    .*\n)*?    image: (\S+)$", _COMPOSE, re.M)
    default = re.search(rf'"{env}",\s*"([^"]+)"', _CONFTEST)
    assert deployed and default, f"image pin for {service!r} not found"
    assert default.group(1) == deployed.group(1)
