"""Bundled Keycloak: production mode on a pre-built image (keycloak/Dockerfile).

Static guards for docker-compose.yml and keycloak/Dockerfile; the runtime check
(build, start, issuer, assets, refusal of a stale image) is
scripts/test-keycloak-prod.sh in CI.
"""

import pathlib
import re

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]
COMPOSE_TEXT = (REPO / "docker-compose.yml").read_text()
KEYCLOAK = yaml.safe_load(COMPOSE_TEXT)["services"]["keycloak"]
DOCKERFILE = (REPO / "keycloak" / "Dockerfile").read_text()

# Keycloak build-time options (`kc.sh build --help`): `start --optimized` refuses
# to start when one of them has a different value at runtime than in the image.
BUILD_TIME_OPTIONS = {
    "KC_DB",
    "KC_FEATURES",
    "KC_FEATURES_DISABLED",
    "KC_HEALTH_ENABLED",
    "KC_HTTP_MANAGEMENT_RELATIVE_PATH",
    "KC_HTTP_RELATIVE_PATH",
    "KC_METRICS_ENABLED",
}


def _dockerfile_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for line in DOCKERFILE.replace("\\\n", " ").splitlines():
        if line.startswith("ENV "):
            env.update(item.split("=", 1) for item in line.split()[1:])
    return env


def test_keycloak_runs_the_optimized_production_server():
    assert "exec /opt/keycloak/bin/kc.sh start --optimized --import-realm" in KEYCLOAK["command"][0]
    assert "start-dev" not in COMPOSE_TEXT
    assert re.search(r"^RUN /opt/keycloak/bin/kc\.sh build$", DOCKERFILE, re.M)


def test_relative_path_is_baked_in_and_checked_from_one_variable():
    # Build arg and runtime value come from the same .env variable: a changed
    # KC_RELATIVE_PATH without a rebuild stops Keycloak instead of leaving it
    # on the old path.
    assert KEYCLOAK["build"]["args"]["KC_HTTP_RELATIVE_PATH"] == "${KC_RELATIVE_PATH:-/}"
    assert KEYCLOAK["environment"]["KC_HTTP_RELATIVE_PATH"] == "${KC_RELATIVE_PATH:-/}"
    assert re.search(r"^ARG KC_HTTP_RELATIVE_PATH=/$", DOCKERFILE, re.M)
    assert _dockerfile_env()["KC_HTTP_RELATIVE_PATH"] == "${KC_HTTP_RELATIVE_PATH}"


def test_other_build_time_options_are_set_only_in_the_image():
    env = _dockerfile_env()
    assert env["KC_DB"] == "postgres"
    assert env["KC_HEALTH_ENABLED"] == "true"
    # Health stays at :9000/health/* in subpath mode too, where the healthcheck asks.
    assert env["KC_HTTP_MANAGEMENT_RELATIVE_PATH"] == "/"
    probe = KEYCLOAK["healthcheck"]["test"][1]
    assert "/dev/tcp/localhost/9000" in probe and "GET /health/ready " in probe
    runtime = set(KEYCLOAK["environment"]) & BUILD_TIME_OPTIONS
    assert runtime == {"KC_HTTP_RELATIVE_PATH"}


def test_hostname_and_cache_settings_for_production():
    env = KEYCLOAK["environment"]
    assert env["KC_HOSTNAME"] == "${KC_HOSTNAME_URL:-https://auth.localhost}"
    assert env["KC_HOSTNAME_STRICT"] == "true"
    assert env["KC_HTTP_ENABLED"] == "true"  # TLS ends at Caddy
    assert env["KC_PROXY_HEADERS"] == "xforwarded"
    assert env["KC_CACHE"] == "local"  # single node, no cluster


def test_base_image_is_pinned_and_updated_by_dependabot():
    (base,) = re.findall(r"^FROM (\S+)", DOCKERFILE, re.M)
    # Keycloak tags rebuilds of a release (base image updates) as X.Y.Z-N, and
    # Dependabot pins that form.
    assert re.fullmatch(
        r"quay\.io/keycloak/keycloak:\d+\.\d+\.\d+(-\d+)?@sha256:[0-9a-f]{64}", base
    )
    # No image: the build is named after the compose project and never pulled.
    assert "image" not in KEYCLOAK
    dependabot = yaml.safe_load((REPO / ".github" / "dependabot.yml").read_text())
    docker = next(u for u in dependabot["updates"] if u["package-ecosystem"] == "docker")
    assert "/keycloak" in docker["directories"]
