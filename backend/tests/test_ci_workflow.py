"""CI workflow guards (.github/workflows/ci.yml): what keeps it safe to run on pull
requests from forks once the repository is public. The token only reads, actions
are pinned by commit, checkouts keep no credentials, every job has a time limit,
and a new push to a pull request cancels its older run."""

from __future__ import annotations

import pathlib
import re
import subprocess  # nosec B404  # git ls-files only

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


def test_third_party_images_are_scanned_at_the_compose_pin():
    # An entry without a build context builds nothing: Trivy scans the image that
    # docker-compose.yml pins for the service of that name, and only reports, as a
    # finding there closes with a new upstream digest, not with a change here.
    images = JOBS["images"]
    third_party = [e for e in images["strategy"]["matrix"]["include"] if not e["context"]]
    assert [(e["name"], e["gate"]) for e in third_party] == [("postgres", "0")]
    services = yaml.safe_load((REPO / "docker-compose.yml").read_text())["services"]
    for entry in third_party:
        assert "build" not in services[entry["name"]]
        assert re.fullmatch(
            r"[a-z0-9./_-]+:[\w.-]+@sha256:[0-9a-f]{64}", services[entry["name"]]["image"]
        )
    builders = [
        s
        for s in images["steps"]
        if s.get("uses", "").startswith(
            ("docker/setup-buildx-action@", "docker/build-push-action@")
        )
    ]
    assert len(builders) == 2 and all(s["if"] == "matrix.context != ''" for s in builders)
    pin = _step("images", "Pinned ")
    assert (pin["if"], pin["id"], pin["env"]) == (
        "matrix.context == ''",
        "pin",
        {"SERVICE": "${{ matrix.name }}"},
    )
    assert 'ref="$(docker compose config --images "$SERVICE")"' in pin["run"]
    (scan,) = [s for _, s in _steps() if s.get("uses", "").startswith("aquasecurity/trivy-action@")]
    assert scan["with"]["image-ref"] == (
        "${{ steps.pin.outputs.ref || format('skriptor/{0}:ci', matrix.name) }}"
    )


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


def _command(text: str) -> str:
    return " ".join(text.replace("\\\n", " ").split())


def test_sast_job_fails_on_every_finding_of_the_locked_tools():
    install = _step("sast", "Install Bandit, Semgrep and zizmor")["run"]
    assert "-r ci/requirements-sast.txt" in install
    scope = (
        "bandit -c backend/pyproject.toml -r backend/app backend/alembic backend/tests scripts"
        " --severity-level all --confidence-level all"
    )
    bandit = _command(_step("sast", "Bandit (Python)")["run"])
    assert bandit == scope
    # The same scan without suppressions, matched against them line by line.
    suppressions = _command(_step("sast", "Bandit suppressions match")["run"])
    assert suppressions == (
        f"{scope} --ignore-nosec --exit-zero -f json -o bandit-all.json"
        " python3 scripts/check-bandit-suppressions.py bandit-all.json"
    )
    semgrep = _command(_step("sast", "Semgrep (registry")["run"])
    assert semgrep.startswith(
        "semgrep scan --metrics=off --disable-version-check --error --max-target-bytes=0"
        " --json-output=semgrep.json "
    )
    assert semgrep.endswith(" .") and "--exclude" not in semgrep
    # Semgrep does not take Dockerfile.gpu for a Dockerfile: its rules run on it by name.
    gpu = _command(_step("sast", "Semgrep (GPU Dockerfile)")["run"])
    assert gpu == (
        "semgrep scan --metrics=off --disable-version-check --error --max-target-bytes=0"
        " --scan-unknown-extensions --json-output=semgrep-gpu.json --config p/dockerfile"
        " backend/Dockerfile.gpu"
    )
    # --error does not fail on files Semgrep could parse only in part: the next step does,
    # for both reports.
    parsed = _command(_step("sast", "Semgrep checked every file")["run"])
    assert parsed == "python3 scripts/check-semgrep-errors.py semgrep.json semgrep-gpu.json"
    zizmor = _command(_step("sast", "zizmor")["run"])
    assert zizmor == "zizmor --offline --persona=auditor --no-progress ."
    # CONTRIBUTING.md documents the same commands for local runs.
    contributing = _command((REPO / "CONTRIBUTING.md").read_text())
    for command in (_command(install), bandit, suppressions, semgrep, gpu, parsed, zizmor):
        assert command in contributing, command


def test_every_dockerfile_semgrep_does_not_detect_gets_the_dockerfile_rules():
    # Semgrep 1.189 takes a file for a Dockerfile only if its name ends in "Dockerfile" or
    # "dockerfile" (semgrep_interfaces/lang.json, case-sensitive), so Dockerfile.gpu,
    # Dockerfile-<x>, x.DOCKERFILE or a Containerfile needs a place in the scan that
    # names it. The candidates are the files Semgrep would scan: tracked ones and new
    # ones git does not ignore.
    try:
        out = subprocess.run(  # nosec B603 B607  # git ls-files: fixed argv, no shell
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=REPO,
            capture_output=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    undetected = sorted(
        name
        for name in set(out.decode().split("\0"))
        if re.search(r"(?i)dockerfile|containerfile", pathlib.PurePosixPath(name).name)
        and not name.endswith(("Dockerfile", "dockerfile"))
    )
    assert "backend/Dockerfile.gpu" in undetected
    gpu = _command(_step("sast", "Semgrep (GPU Dockerfile)")["run"]).split()
    assert [name for name in undetected if name not in gpu] == []


def test_file_lists_are_not_word_split():
    # shellcheck SC2046: an unquoted $(git ls-files ...) splits names at whitespace and
    # expands globs in them; a file list goes NUL-separated through xargs -0 instead.
    for name, step in _steps():
        assert "$(git ls-files" not in step.get("run", ""), name
    compose = _step("compose", "Validate compose")["run"]
    assert "git ls-files -z '*Dockerfile*'" in compose
    assert "xargs -0 python3 scripts/check-image-pins.py" in compose


# A guard line of the GPU-lock audit: grep for the exact pin (dots escaped, a space after
# the version), and an error that names the advisory to stop ignoring.
_GUARD = re.compile(
    r"grep -q '\^(?P<name>[a-z0-9][a-z0-9._-]*)==(?P<version>[^ ']+) ' \"\$lock\""
    r" \|\| \{ echo \"::error::(?P<message>[^\"]+)\"; exit 1; \}"
)


def test_gpu_lock_audit_ignores_only_documented_advisories_of_the_pinned_versions():
    # pip-audit ignores an advisory of the GPU lock only while the lock pins the version it
    # was accepted for: a guard per --ignore-vuln fails the step once that pin moves (this
    # test fails on it locally already), and docs/SECURITY.md lists every accepted advisory
    # in its overview table, in all three languages, at that version. The base lock ignores
    # none.
    run = _command(_step("audit", "pip-audit (backend/requirements-gpu.lock)")["run"])
    assert run.startswith("lock=backend/requirements-gpu.lock ")
    audit = run.index("pip-audit --require-hashes")
    assert run[audit:].startswith(
        'pip-audit --require-hashes --disable-pip --progress-spinner off -r "$lock" '
    )
    # The whole tail is fixed: no other spelling (--ignore-vuln=ID, the abbreviation
    # --ignore ID) and no other option can slip in unguarded.
    assert re.fullmatch(
        r'pip-audit --require-hashes --disable-pip --progress-spinner off -r "\$lock"'
        r"( --ignore-vuln GHSA(-[0-9a-z]{4}){3})*",
        run[audit:],
    ), run[audit:]
    ignored = re.findall(r"--ignore-vuln (\S+)", run[audit:])
    # None left is fine: closing the last accepted advisory removes its ignore and guard.
    assert len(set(ignored)) == len(ignored), ignored
    guards = list(_GUARD.finditer(run))
    assert all(guard.end() < audit for guard in guards)
    lock = (REPO / "backend" / "requirements-gpu.lock").read_text()
    pins = dict(re.findall(r"^([a-z0-9][a-z0-9._-]*)==(\S+) \\$", lock, re.M))
    docs = REPO / "docs"
    tables = {
        path.relative_to(REPO): [
            line for line in path.read_text().splitlines() if line.startswith("| ")
        ]
        for path in (docs / "SECURITY.md", docs / "de" / "SECURITY.md", docs / "fr" / "SECURITY.md")
    }
    accepted = []
    for guard in guards:
        version = guard["version"].replace("\\.", ".")
        assert guard["version"] == version.replace(".", "\\."), guard[0]
        assert pins.get(guard["name"]) == version, guard[0]
        # The same pattern as a Python regex: the guard passes on the lock as it is.
        assert re.search(f"^{guard['name']}=={guard['version']} ", lock, re.M), guard[0]
        (vuln,) = [v for v in ignored if v in guard["message"]]
        accepted.append(vuln)
        for path, rows in tables.items():
            (row,) = [row for row in rows if vuln in row]
            assert version in row, (path, vuln)
    assert sorted(accepted) == sorted(ignored)
    assert "--ignore" not in _step("audit", "pip-audit (backend/requirements.lock)")["run"]
    # A failed scan does not skip the scans after it (it skipped npm audit on 2026-12-22),
    # and no scan may fail without failing the required check.
    for name in ("pip-audit (backend/requirements-gpu.lock)", "npm audit"):
        assert _step("audit", name).get("if") == "${{ !cancelled() }}", name
    for name in (
        "pip-audit (backend/requirements.lock)",
        "pip-audit (backend/requirements-gpu.lock)",
        "npm audit",
    ):
        assert "continue-on-error" not in _step("audit", name), name
