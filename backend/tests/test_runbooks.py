"""docs/RUNBOOKS.md stays runnable: the services, secrets, volumes, make targets, CLI
commands, Celery app and queue, Redis keys, database names and table columns its commands
name exist in this checkout, its tables cover every secret and volume, each shell block
parses, and a failing step stops the rest of its ``&&`` chain. Runbooks are read in an
emergency; a renamed service must fail here, not there."""

from __future__ import annotations

import importlib
import os
import pathlib
import re
import shlex
import shutil
import subprocess  # nosec B404  # test harness: fixed argv lists, no shell

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parents[2]
DOC = (REPO / "docs" / "RUNBOOKS.md").read_text(encoding="utf-8")
COMPOSE = yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))
SERVICES = set(COMPOSE["services"])

_FENCE = re.compile(r"^ *```bash\n(.*?)^ *```$", re.M | re.S)
BLOCKS = _FENCE.findall(DOC)
_SEPARATORS = ";&|<>()\n"


def _commands() -> list[list[str]]:
    """Every simple command of the shell blocks as shell words (quotes resolved)."""
    out: list[list[str]] = []
    for block in BLOCKS:
        text = re.sub(r"(?m)(^|[ \t])#.*$", "", block.replace("\\\n", " "))
        lex = shlex.shlex(text, posix=True, punctuation_chars=_SEPARATORS)
        lex.whitespace = " \t\r"  # newlines end a command, like in the shell
        lex.wordchars += ":,@%+$={}"  # word characters for the shell, not separators
        cmd: list[str] = []
        for tok in lex:
            if set(tok) <= set(_SEPARATORS):
                if cmd:
                    out.append(cmd)
                cmd = []
            else:
                cmd.append(tok)
        if cmd:
            out.append(cmd)
    return out


COMMANDS = _commands()


def _section(title: str) -> str:
    m = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", DOC, re.M | re.S)
    assert m, f"section {title!r} missing"
    return m.group(1)


def _first_column_names(section: str) -> set[str]:
    """Backticked plain names in the first column of the section's tables."""
    cells = [row.split("|")[1] for row in section.splitlines() if row.startswith("| `")]
    return set(re.findall(r"`([a-z_]+)`", " ".join(cells)))


def _compose_services(cmd: list[str]) -> list[str]:
    """Service names a ``docker compose`` command addresses ($-variables skipped)."""
    for i in range(len(cmd) - 2):
        if cmd[i : i + 2] == ["docker", "compose"]:
            sub, args = cmd[i + 2], cmd[i + 3 :]
            break
    else:
        return []
    words, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in ("--since", "--tail", "-t", "--timeout", "-e", "-u", "-w"):
            skip = True  # option with a value
        elif not a.startswith("-"):
            words.append(a)
    if sub in ("exec", "run"):
        words = words[:1]
    elif sub == "cp":
        words = [w.split(":", 1)[0] for w in words if ":" in w]
    elif sub not in ("up", "stop", "start", "restart", "logs", "ps"):
        return []
    return [w for w in words if not w.startswith("$")]


def _exec_calls() -> list[tuple[str, str]]:
    """(service, rest of the command line) of every ``docker compose exec``."""
    calls = []
    for cmd in COMMANDS:
        services = _compose_services(cmd)
        if services and "exec" in cmd:
            rest = cmd[cmd.index(services[0], cmd.index("exec")) + 1 :]
            calls.append((services[0], " ".join(rest)))
    return calls


def test_blocks_found():
    assert len(BLOCKS) >= 10 and len(COMMANDS) >= 40


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
@pytest.mark.parametrize("block", BLOCKS, ids=lambda b: b.strip().splitlines()[0][:50])
def test_shell_blocks_parse(block):
    proc = subprocess.run(["bash", "-n"], input=block, text=True, capture_output=True)  # nosec B603 B607  # test: bash -n only parses a repo doc block
    assert proc.returncode == 0, proc.stderr


def test_compose_services_exist():
    named = {s for cmd in COMMANDS for s in _compose_services(cmd)}
    assert {"api", "postgres", "redis", "keycloak", "keycloak-db"} <= named
    assert named <= SERVICES, named - SERVICES
    # "$W" stands for the worker of the active profile.
    workers = set(re.findall(r"\bW=([\w-]+)", DOC))
    assert workers == {"worker", "worker-gpu"} and workers <= SERVICES


def test_worker_variable_is_checked_before_use():
    """A block that uses "$W" aborts first while it is unset: a section opened from a
    link skips the preamble, and ``docker compose stop api ""`` stops nothing."""
    uses = [b for b in BLOCKS if re.search(r"\$\{?W\b", b)]
    assert len(uses) >= 3
    for block in uses:
        assert re.search(r"\$\{?W\b.{0,2}", block).group().startswith("${W:?"), block


def test_database_names_come_from_the_containers():
    """The app database commands read role and database from the postgres container
    (.env.subpath.example renames both); the bundled Keycloak's are fixed in compose."""
    env = {s: COMPOSE["services"][s]["environment"] for s in ("postgres", "keycloak-db")}
    assert {"POSTGRES_USER", "POSTGRES_DB"} <= set(env["postgres"])
    assert env["keycloak-db"]["POSTGRES_USER"] == env["keycloak-db"]["POSTGRES_DB"] == "keycloak"
    allowed = {
        "postgres": {"-U": {'"$POSTGRES_USER"'}, "-d": {'"$POSTGRES_DB"', "postgres"}},
        "keycloak-db": {"-U": {"keycloak"}, "-d": {"keycloak", "postgres"}},
    }
    seen = set()
    for service, rest in _exec_calls():
        for flag, value in re.findall(r"(-[Ud]) (\S+)", rest) if service in allowed else ():
            assert value in allowed[service][flag], (service, rest)
            seen.add((service, flag))
    assert seen == {(s, f) for s in allowed for f in ("-U", "-d")}


_LOG_CALL = '#!/bin/sh\necho "${0##*/} $*" >> "$LOG"\ncase "$*" in *"$FAIL"*) exit 1 ;; esac\n'
# Like `make secrets`: write each missing secret file, here with the content $NEW.
_MAKE_SECRETS = 'for f in $SECRETS; do [ -e secrets/$f ] || printf %s "$NEW" > secrets/$f; done\n'
_STUBS = {
    "docker": _LOG_CALL,
    "make": _LOG_CALL + _MAKE_SECRETS,
    "mv": _LOG_CALL + f'exec {shutil.which("mv")} "$@"\n',
}


def _run_block(tmp_path: pathlib.Path, marker: str, *, fail: str, new: str = "new") -> str:
    """Run the block holding ``marker`` with stubbed docker/make (calls matching ``fail``
    exit 1) in a scratch checkout; return the logged docker/make/mv calls."""
    (block,) = (b for b in BLOCKS if marker in b)
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for tool, script in _STUBS.items():
        (stubs / tool).write_text(script)
        (stubs / tool).chmod(0o755)
    work = tmp_path / "work"
    (work / "secrets").mkdir(parents=True)
    for name in COMPOSE["secrets"]:
        (work / "secrets" / name).write_text("old")
    for dump in re.findall(r"\b(?:KC)?DUMP=(\S+)", block):
        (work / dump).parent.mkdir(parents=True, exist_ok=True)
        (work / dump).write_bytes(b"dump")
    log = tmp_path / "calls.log"
    env = {**os.environ, "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}"}
    env.update(LOG=str(log), FAIL=fail, NEW=new, SECRETS=" ".join(COMPOSE["secrets"]), W="worker")
    subprocess.run(  # nosec B603 B607  # test: repo runbook block, stubbed docker/make/mv
        ["bash", "-c", block], cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True
    )
    return log.read_text()


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
@pytest.mark.parametrize(
    ("marker", "fail", "never"),
    [
        ("secrets/postgres_password.old", "exec -T postgres", "up -d"),
        ("secrets/kc_db_password.old", "exec -T keycloak-db", "up -d"),
        ("secrets/app_secret_key.old", "UPDATE users", "mv "),
        ("secrets/app_secret_key.old", "exec -T redis", "mv "),
        ("kcadm.sh", "exec keycloak bash", "mv "),
        ("kcadm.sh", "compose cp", "mv "),
        ("DROP DATABASE $POSTGRES_DB", "stop api", "DROP DATABASE"),
        ("DROP DATABASE $POSTGRES_DB", "pg_restore --list", "DROP DATABASE"),
        ("DROP DATABASE $POSTGRES_DB", "pg_restore -U", "UPDATE jobs"),
        ("DROP DATABASE keycloak", "stop keycloak", "DROP DATABASE"),
        ("DROP DATABASE keycloak", "pg_restore --list", "DROP DATABASE"),
        ("DROP DATABASE keycloak", "pg_restore -U", "up -d"),
    ],
)
def test_failed_step_stops_the_chain(tmp_path, marker, fail, never):
    """A pasted block runs on after a failed line, so the steps that change state are
    chained: with ``docker`` failing at one step, nothing behind it runs (no recreate
    with a password the database never got, no DROP without a stopped api and a
    readable dump, no secret swapped in after a failed kcadm call)."""
    calls = _run_block(tmp_path, marker, fail=fail)
    assert fail in calls  # the step was reached
    assert never not in calls, calls


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
@pytest.mark.parametrize(
    ("marker", "never"),
    [
        ("secrets/postgres_password.old", "exec -T postgres"),
        ("secrets/kc_db_password.old", "exec -T keycloak-db"),
        ("secrets/app_secret_key.old", "up -d"),
    ],
)
def test_empty_new_secret_is_not_applied(tmp_path, marker, never):
    """``ALTER ROLE … PASSWORD ''`` clears the role's password; an empty file from a
    failed generator (gen-secrets.sh writes one when openssl fails) must stop the chain."""
    calls = _run_block(tmp_path, marker, fail="-no-such-call-", new="")
    assert "make secrets" in calls
    assert never not in calls, calls


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_secret_key_rotation_restarts_the_worker(tmp_path):
    """The worker finishes account erasures and derives their ``email_ref`` from
    ``app_secret_key``: left on the old key, it would miss the audit rows and the
    lockout filed under the new one. The rotation stops it with api and maintenance
    and recreates all three on the new key, and the table says so."""
    calls = _run_block(tmp_path, "secrets/app_secret_key.old", fail="-no-such-call-")
    stop = calls.index("docker compose stop api maintenance worker")
    assert stop < calls.index("mv secrets/app_secret_key")
    assert calls.rstrip().endswith("docker compose up -d --force-recreate api maintenance worker")
    (row,) = (r for r in DOC.splitlines() if r.startswith("| `app_secret_key` |"))
    assert row.split("|")[2].strip() == '`api maintenance "$W"`'


def test_restore_stops_maintenance_migrates_and_replays_erasures():
    """The restore keeps the maintenance service out with api and worker (its runs would
    act on a half-restored database), brings the dump to the current schema before it
    touches jobs, and repeats the deletions made since the dump before the stack starts."""
    section = _section("Wiederherstellung")
    assert 'docker compose stop api maintenance "${W:?' in section
    chain = next(b for b in BLOCKS if "DROP DATABASE $POSTGRES_DB" in b)
    assert chain.index("docker compose run --rm migrate") < chain.index("UPDATE jobs")
    after = section[section.index("UPDATE jobs") :]
    assert after.index("make erasure-replay") < after.index("docker compose up -d")


def test_named_secret_files_exist():
    named = set(re.findall(r"secrets/([a-z_]+)", DOC))
    assert named and named <= set(COMPOSE["secrets"]), named - set(COMPOSE["secrets"])


def test_rotation_table_covers_every_secret():
    assert _first_column_names(_section("Secrets rotieren")) == set(COMPOSE["secrets"])


def test_volume_table_covers_every_volume():
    assert _first_column_names(_section("Wiederherstellung")) == set(COMPOSE["volumes"])


def test_make_targets_exist():
    targets = set(re.findall(r"^([A-Za-z][\w-]*):", (REPO / "Makefile").read_text(), re.M))
    used = set(re.findall(r"\bmake ([a-z][\w-]*)", DOC))
    assert used and used <= targets, used - targets


def test_manage_subcommands_exist():
    from app.manage import main

    used = set(re.findall(r"python -m app\.manage ([a-z][\w-]*)", DOC))
    assert used
    for sub in used:
        with pytest.raises(SystemExit) as exc:
            main([sub, "--help"])
        assert exc.value.code == 0, sub


def test_celery_app_and_queue_match_the_workers():
    from app.transcription.celery_app import QUEUE, celery_app

    calls = re.findall(r"celery -A ([\w.]+) (?:control|inspect) (\w+)(?: (\w+))?", DOC)
    assert {c[1] for c in calls} == {"cancel_consumer", "active", "add_consumer"}
    for path, action, arg in calls:
        module, _, attr = path.rpartition(".")
        assert getattr(importlib.import_module(module), attr) is celery_app
        if action in ("cancel_consumer", "add_consumer"):
            assert arg == QUEUE
    # Both worker images consume exactly that queue with that app.
    for dockerfile in ("Dockerfile", "Dockerfile.gpu"):
        text = (REPO / "backend" / dockerfile).read_text()
        assert f'"-A", "{calls[0][0]}"' in text and f'"-Q", "{QUEUE}"' in text, dockerfile


def test_session_cleanup_targets_the_session_keys():
    from app.config import Settings
    from app.security.sessions import SESSION_PREFIX, USER_INDEX_PREFIX

    assert f'for p in "{SESSION_PREFIX}*" "{USER_INDEX_PREFIX}*"' in DOC
    dbs = set(re.findall(r"redis-cli -n (\d+)", DOC))
    assert dbs == {str(Settings.model_fields["redis_db_sessions"].default)}


def test_sql_uses_existing_columns_and_job_states():
    import app.models  # noqa: F401  (registers the tables)
    from app.db import Base
    from app.models import JobStatus

    statements = re.findall(r'-c\s+(?:\\\n\s*)?"((?:SELECT|UPDATE) [^"]+)"', DOC)
    assert len(statements) >= 4
    states = {s.value for s in JobStatus}
    for sql in statements:
        table = re.search(r"\b(?:UPDATE|FROM) (\w+)", sql).group(1)
        columns = set(Base.metadata.tables[table].columns.keys())
        # SQL keywords are upper case in the runbook; lower-case words are identifiers.
        words = set(re.findall(r"\b[a-z_]+\b", re.sub(r"'[^']*'", "", sql)))
        assert words - {table, "now", "count", "true", "false"} <= columns, sql
        for group in re.findall(r"status (?:= '\w+'|IN \([^)]*\))", sql):
            assert set(re.findall(r"'(\w+)'", group)) <= states, sql


def _slug(heading: str) -> str:
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def test_links_to_runbook_sections_resolve():
    anchors = {_slug(h) for h in re.findall(r"^#+ (.+)$", DOC, re.M)}
    sources = [DOC, *(p.read_text(encoding="utf-8") for p in (REPO / "docs").glob("*.md"))]
    sources.append((REPO / "README.md").read_text(encoding="utf-8"))
    links = set()
    for text in sources:
        links |= set(re.findall(r"RUNBOOKS\.md#([\w-]+)", text))
    links |= set(re.findall(r"\]\(#([\w-]+)\)", DOC))
    assert links and links <= anchors, links - anchors
