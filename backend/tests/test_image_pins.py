"""Image pins that must agree: testcontainers run the Postgres/Redis tags that
docker-compose.yml deploys, and the backup image has the databases' Postgres major."""

from __future__ import annotations

import pathlib
import re

import pytest

pytestmark = pytest.mark.unit

_TESTS = pathlib.Path(__file__).resolve().parent
_COMPOSE = (_TESTS.parent.parent / "docker-compose.yml").read_text()
_CONFTEST = (_TESTS / "conftest.py").read_text()
_BACKUP_DOCKERFILE = (_TESTS.parent.parent / "backup" / "Dockerfile").read_text()


@pytest.mark.parametrize(
    ("service", "env"), [("postgres", "TEST_POSTGRES_IMAGE"), ("redis", "TEST_REDIS_IMAGE")]
)
def test_default_test_image_matches_compose(service, env):
    deployed = re.search(rf"^  {service}:\n(?:    .*\n)*?    image: (\S+)$", _COMPOSE, re.M)
    default = re.search(rf'"{env}",\s*"([^"]+)"', _CONFTEST)
    assert deployed and default, f"image pin for {service!r} not found"
    assert default.group(1) == deployed.group(1)


def test_backup_image_has_the_postgres_major_of_the_databases():
    # pg_dump refuses a server of a newer major version, and pg_restore needs a server
    # at least as new as the dump. Dependabot bumps minors of both files separately.
    base = re.search(r"^FROM postgres:(\d+)\.", _BACKUP_DOCKERFILE, re.M)
    servers = re.findall(r"^    image: postgres:(\d+)\.", _COMPOSE, re.M)
    assert base and len(servers) == 2  # postgres + keycloak-db
    assert set(servers) == {base.group(1)}
