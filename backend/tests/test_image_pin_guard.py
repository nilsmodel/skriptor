"""scripts/check-image-pins.py: the CI guard that third-party images are digest-pinned."""

from __future__ import annotations

import importlib.util
import json
import pathlib

import pytest

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "check-image-pins.py"

_spec = importlib.util.spec_from_file_location("check_image_pins", SCRIPT)
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

D = "@sha256:" + "a" * 64


def unpinned(text: str, build_args: dict[str, str] | None = None) -> list[str]:
    return [r for r in guard.dockerfile_refs(text, build_args) if not guard.is_pinned(r)]


@pytest.mark.parametrize(
    "ref",
    [
        "redis",  # Docker Hub library image: neither tag nor registry
        "redis:7.4",
        "quay.io/keycloak/keycloak:26.8.0",
        "redis@sha256:abc",  # truncated digest
        "redis@sha256:" + "A" * 64,  # digests are lowercase hex
        "redis:7.4@" + "a" * 64,  # algorithm missing
        "",
    ],
)
def test_not_pinned(ref):
    assert not guard.is_pinned(ref)


@pytest.mark.parametrize("ref", ["redis" + D, "redis:7.4" + D, "quay.io/x/y:1" + D])
def test_pinned(ref):
    assert guard.is_pinned(ref)


def test_bare_image_name_is_not_taken_for_a_stage():
    # The old shell guard skipped every FROM without ':' or '/' as a stage name.
    assert unpinned("FROM alpine\nRUN true\n") == ["alpine"]
    assert unpinned("FROM redis AS cache\n") == ["redis"]


def test_declared_stages_and_scratch_are_not_images():
    text = f"""
FROM python:3.13{D} AS base
FROM base AS api
FROM API AS final
COPY --from=base /venv /venv
COPY --from=0 /x /x
RUN --mount=type=cache,target=/root/.cache --mount=type=bind,from=api,target=/src true
FROM scratch
"""
    assert unpinned(text) == []


def test_stage_name_counts_only_after_its_declaration():
    text = f"FROM api\nFROM python{D} AS api\n"
    assert unpinned(text) == ["api"]


def test_platform_flag_lowercase_tabs_and_continuations():
    text = (
        "from --platform=$BUILDPLATFORM node:22 AS build\n"
        "FROM\talpine:3\n"
        "FROM \\\n  # comment inside the continuation\n  debian:13 \\\n  AS deb\n"
        f"FROM --platform=linux/arm64 busybox{D}\n"
    )
    assert unpinned(text) == ["node:22", "alpine:3", "debian:13"]


def test_copy_and_run_mount_sources_are_checked():
    text = f"""
FROM python{D} AS base
COPY --chown=1:1 --from=ghcr.io/astral-sh/uv:0.9 /uv /bin/uv
ADD --from=busybox /bin/sh /sh
COPY --from=busybox{D} /bin/true /true
RUN --mount=type=bind,from=golang:1.25,source=/usr/local/go,target=/go true
RUN echo --from=not-a-flag
"""
    assert unpinned(text) == ["ghcr.io/astral-sh/uv:0.9", "busybox", "golang:1.25"]


def test_syntax_directive_is_checked():
    assert unpinned("# syntax=docker/dockerfile:1.9\nFROM scratch\n") == ["docker/dockerfile:1.9"]
    assert unpinned("#SYNTAX = docker/dockerfile:1\n# check=error=true\nFROM scratch\n") == [
        "docker/dockerfile:1"
    ]
    assert (
        unpinned(f"# check=error=true\n# syntax=docker/dockerfile:1.9.0{D}\nFROM scratch\n") == []
    )


def test_syntax_after_the_directive_block_is_a_plain_comment():
    # BuildKit stops reading directives at the first other line; it ignores this one too.
    assert unpinned("# a comment\n# syntax=docker/dockerfile:1\nFROM scratch\n") == []
    assert unpinned("\n# syntax=docker/dockerfile:1\nFROM scratch\n") == []


def test_global_args_are_expanded():
    text = (
        "ARG TAG=25.10-py3\n"
        f"ARG DIGEST={D[1:]}\n"
        "ARG BASE=nvcr.io/nvidia/pytorch\n"
        "FROM ${BASE}:${TAG}@${DIGEST}\n"
        "ARG LATE=alpine\n"
        "FROM $LATE\n"  # stage-scoped ARG: empty in FROM
    )
    assert unpinned(text) == [""]
    assert unpinned(text, {"DIGEST": "sha256:short"}) == [
        "nvcr.io/nvidia/pytorch:25.10-py3@sha256:short",
        "",
    ]


def test_arg_without_value_and_default_forms():
    text = "ARG IMG\nFROM ${IMG}\nFROM ${IMG:-redis}\nFROM x${IMG:+y}\n"
    assert unpinned(text) == ["", "redis", "x"]
    assert unpinned(text, {"IMG": "valkey" + D}) == ["xy"]


def _service(tmp_path, dockerfile: str, **build) -> dict:
    (tmp_path / "Dockerfile").write_text(dockerfile)
    return {"build": {"context": str(tmp_path), "dockerfile": "Dockerfile", **build}}


def test_compose_bare_and_tagged_images_are_rejected():
    config = {
        "services": {
            "redis": {"image": "redis"},
            "db": {"image": "postgres:17"},
            "ok": {"image": "minio/minio" + D},
        }
    }
    assert guard.compose_findings(config) == [
        "compose service db: postgres:17",
        "compose service redis: redis",
    ]


def test_compose_locally_built_images_are_exempt(tmp_path):
    api = _service(tmp_path, f"FROM python{D}\n")
    api["image"] = "skriptor/api:0.2.0"
    config = {
        "services": {
            "api": api,
            # Runs the image `api` builds, without its own build: section.
            "maintenance": {"image": "skriptor/api:0.2.0"},
            # Nobody builds this one: it would be pulled from a registry.
            "other": {"image": "skriptor/other:0.2.0"},
        }
    }
    assert guard.compose_findings(config) == ["compose service other: skriptor/other:0.2.0"]


def test_compose_checks_dockerfiles_with_their_build_args(tmp_path):
    svc = _service(tmp_path, "ARG BASE=alpine:3\nFROM ${BASE}\n", args={"BASE": "alpine" + D})
    assert guard.compose_findings({"services": {"w": svc}}) == []
    svc["build"]["args"] = {"BUILDKIT_SYNTAX": "docker/dockerfile:1"}
    findings = guard.compose_findings({"services": {"w": svc}})
    assert findings[0] == "compose service w (BUILDKIT_SYNTAX): docker/dockerfile:1"
    assert findings[1].endswith("Dockerfile: alpine:3")
    inline = {"build": {"context": str(tmp_path), "dockerfile_inline": "FROM busybox\n"}}
    assert guard.compose_findings({"services": {"i": inline}}) == [
        "compose service i (dockerfile_inline): busybox"
    ]


def test_cli_reports_and_fails(tmp_path, capsys):
    bad = tmp_path / "Dockerfile"
    bad.write_text("# syntax=docker/dockerfile:1.9\nFROM alpine\n")
    compose = tmp_path / "compose.json"
    compose.write_text(json.dumps({"services": {"r": {"image": "redis"}}}))
    assert guard.main(["--compose-json", str(compose), str(bad)]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "not digest-pinned: compose service r: redis"
    assert out[1].endswith("Dockerfile: docker/dockerfile:1.9")
    assert out[2].endswith("Dockerfile: alpine")

    bad.write_text(f"# syntax=docker/dockerfile:1.9.0{D}\nFROM alpine{D}\n")
    compose.write_text(json.dumps({"services": {"r": {"image": "redis" + D}}}))
    assert guard.main(["--compose-json", str(compose), str(bad)]) == 0
    with pytest.raises(SystemExit):
        guard.main([])


@pytest.mark.parametrize(
    "dockerfile",
    sorted(REPO.glob("*/Dockerfile*")),
    ids=lambda p: p.relative_to(REPO).as_posix(),
)
def test_repository_dockerfiles_are_pinned(dockerfile):
    assert guard.dockerfile_findings(str(dockerfile), dockerfile.read_text()) == []


def test_backend_buildkit_frontend_is_pinned():
    refs = guard.dockerfile_refs((REPO / "backend" / "Dockerfile").read_text())
    assert refs[0].startswith("docker/dockerfile:")
    assert guard.is_pinned(refs[0])
