"""CI workflow guards (.github/workflows/ci.yml): what keeps it safe to run on pull
requests from forks once the repository is public. The token only reads, actions
are pinned by commit, checkouts keep no credentials, every job has a time limit,
and a new push to a pull request cancels its older run."""

from __future__ import annotations

import pathlib
import re

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]
CI = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())
JOBS: dict = CI["jobs"]


def _steps():
    for name, job in JOBS.items():
        for step in job["steps"]:
            yield name, step


def test_token_only_reads():
    assert CI["permissions"] == {"contents": "read"}
    assert [name for name, job in JOBS.items() if "permissions" in job] == []


def test_actions_are_pinned_by_commit_sha():
    for name, step in _steps():
        if "uses" in step:
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step["uses"]), (name, step)


def test_checkouts_keep_no_credentials():
    for name, step in _steps():
        if step.get("uses", "").startswith("actions/checkout@"):
            assert step["with"]["persist-credentials"] is False, name


def test_every_job_has_a_time_limit():
    # GitHub's default is 6 hours: a hung or abused job would hold a runner that long.
    for name, job in JOBS.items():
        assert 0 < job.get("timeout-minutes", 0) <= 45, name


def test_new_pull_request_push_cancels_the_older_run_only():
    concurrency = CI["concurrency"]
    assert concurrency["cancel-in-progress"] is True
    group = concurrency["group"]
    # Pull requests share a group per number; push, schedule and manual runs get one
    # of their own (the run ID), so none of them is ever cancelled. No fork-controlled
    # string (head_ref, branch names) goes into the expression.
    assert "format('pr-{0}', github.event.pull_request.number)" in group
    assert "github.run_id" in group
    assert "head_ref" not in group and "github.ref" not in group


def _step(job: str, name: str) -> dict:
    (step,) = [s for s in JOBS[job]["steps"] if s.get("name", "").startswith(name)]
    return step


def test_floating_caddy_tag_only_in_weekly_and_manual_runs():
    # Third-party images run by digest; the one exception is the early warning
    # against the newest Caddy, kept out of pushes and pull requests.
    step = _step("compose", "Validate Caddyfiles")
    assert step["env"]["LATEST_CADDY"] == (
        '${{ contains(fromJSON(\'["schedule", "workflow_dispatch"]\'), github.event_name)'
        " && 'caddy:2-alpine' || '' }}"
    )
    assert all("caddy:2-alpine" not in s.get("run", "") for _, s in _steps())


def test_buildkit_daemon_is_digest_pinned():
    (setup,) = [
        s for _, s in _steps() if s.get("uses", "").startswith("docker/setup-buildx-action@")
    ]
    assert re.fullmatch(
        r"image=moby/buildkit:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}", setup["with"]["driver-opts"]
    )


def test_trivy_cli_is_checksum_verified_and_nothing_comes_from_the_cache():
    install = _step("images", "Install Trivy CLI")
    assert re.fullmatch(r"[0-9a-f]{64}", install["env"]["TRIVY_SHA256"])
    assert '"${TRIVY_SHA256}  $RUNNER_TEMP/trivy.tgz" | sha256sum -c -' in install["run"]
    (scan,) = [s for _, s in _steps() if s.get("uses", "").startswith("aquasecurity/trivy-action@")]
    # skip-setup-trivy: the action's installer neither downloads nor caches a binary;
    # cache: no vulnerability database from the Actions cache either.
    assert scan["with"]["skip-setup-trivy"] is True and scan["with"]["cache"] is False
    assert "version" not in scan["with"]


def _needs(job: str) -> list[str]:
    needs = JOBS[job].get("needs", [])
    return [needs] if isinstance(needs, str) else needs


def test_jobs_install_from_a_lock_only_after_the_lock_check():
    # pip obeys option lines in a requirements file (--extra-index-url and the like), and
    # code of an installed package runs in the job: the format, pin and PyPI hash checks
    # come first, in a job of their own that every installing job waits for.
    check = _step("locks", "Locks in sync")["run"]
    assert "check requirements.lock lock pyproject.toml" in check
    assert "check requirements-dev.lock lock " in check
    assert "for src in ../ci/requirements-*.in; do" in check
    # The 7-day rule of `make lock-ci` holds for the committed CI tool locks too.
    assert 'check "${src%.in}.txt" lock-ci "$src" --exclude-newer "$cutoff"' in check
    installing = {
        name
        for name, step in _steps()
        if re.search(r"pip install [^\n]*-r \S+\.(lock|txt)", step.get("run", ""))
    }
    assert "backend" in installing and "audit" in installing
    for name in installing:
        assert "locks" in _needs(name), name
    assert not any("pip install" in step.get("run", "") for step in JOBS["locks"]["steps"])


def test_python_tools_come_only_from_hash_locks():
    # No unpinned `pip install pip`, no `pip install .[dev]` resolving at run time.
    installs = [
        (name, cmd)
        for name, step in _steps()
        for cmd in re.findall(r"pip install[^\n]*", step.get("run", ""))
    ]
    assert installs
    for name, cmd in installs:
        assert re.fullmatch(
            r"pip install --require-hashes --only-binary=:all: -r \S+\.(lock|txt)", cmd
        ), (name, cmd)
