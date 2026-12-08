"""Backup service (profile: backup): backup/skriptor-backup.sh and backup/restore-probe.sh.

The scripts run for real under bash; pg_dump, age, mcli, the throwaway PostgreSQL
(initdb, pg_ctl, createdb, pg_restore, psql) and zstd are replaced by stubs on PATH.
The stub age writes a header line naming the recipients and then the plaintext, so the
tests can see what was encrypted to whom.
"""

from __future__ import annotations

import io
import os
import pathlib
import re
import shutil
import signal
import stat
import subprocess  # nosec B404  # test harness: fixed argv lists, no shell
import tarfile
import time
from datetime import UTC, datetime, timedelta

import pytest
import yaml

from app.config import settings

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash"),
]

REPO = pathlib.Path(__file__).resolve().parents[2]
BACKUP = REPO / "backup" / "skriptor-backup.sh"
PROBE = REPO / "backup" / "restore-probe.sh"
KEY1 = "age1" + "q" * 58
KEY2 = "age1" + "p" * 58
TS_RE = r"\d{8}-\d{6}"

STUBS = {
    "pg_isready": "exit 0\n",
    # Writes a partial dump first, like the real pg_dump does before it fails.
    "pg_dump": """\
echo "$PGPASSWORD $*" >> "$STUB_LOG/pg_dump"
db=
while [ $# -gt 0 ]; do [ "$1" = -d ] && db=$2; shift; done
printf 'DUMP:%s\\n' "$db"
case " $STUB_FAIL " in *" pg_dump:$db "*) exit 1 ;; esac
exit 0
""",
    "age": """\
mode=e out= recips= id= in=
while [ $# -gt 0 ]; do
  case $1 in
    -e) ;; -d) mode=d ;;
    -r) recips="$recips $2"; shift ;;
    -o) out=$2; shift ;;
    -i) id=$2; shift ;;
    *) in=$1 ;;
  esac
  shift
done
if [ $mode = d ]; then
  grep -qx GOODKEY "$id" || { echo "age: no identity matched" >&2; exit 1; }
  tail -n +2 "$in"
  exit 0
fi
for r in $recips; do
  case $r in age1*) ;; *) echo "age: malformed recipient $r" >&2; exit 1 ;; esac
done
[ "$out" = /dev/null ] && exit 0
case " $STUB_FAIL " in *" age "*) echo partial > "$out"; exit 1 ;; esac
{ echo "AGE$recips"; cat; } > "$out"
""",
    # Keeps the alias in its config dir like the real one (~/.mcli without --config-dir).
    # STUB_MIRROR_SECONDS: the copy takes that long and writes the objects at the end.
    "mcli": """\
echo "$*" >> "$STUB_LOG/mcli"
cfg=$STUB_LOG/home-mcli
if [ "$1" = --config-dir ]; then cfg=$2; shift 2; fi
echo "$cfg" >> "$STUB_LOG/mcli.config_dirs"
case $1 in
  alias) mkdir -p "$cfg" && cat > "$cfg/config.json" && cp "$cfg/config.json" "$STUB_LOG/mcli.stdin" ;;
  mirror)
    [ -f "$cfg/config.json" ] || { echo "mcli: alias not found" >&2; exit 1; }
    case " $STUB_FAIL " in *" mcli "*) exit 1 ;; esac
    for a; do dst=$a; done
    if [ -n "${STUB_MIRROR_SECONDS:-}" ]; then
      touch "$STUB_LOG/mirroring"
      sleep "$STUB_MIRROR_SECONDS"
    fi
    mkdir -p "$dst/transcripts/u1/j1"
    echo '{"segments": []}' > "$dst/transcripts/u1/j1/result.json"
    touch "$STUB_LOG/mirrored"
    ;;
  *) exit 2 ;;
esac
""",
    "zstd": "cat\n",
    "initdb": "exit 0\n",
    "pg_ctl": 'echo "$*" >> "$STUB_LOG/pg_ctl"\n',
    "createdb": "exit 0\n",
    "pg_restore": """\
data=$(cat)
case $data in *CORRUPT*) echo "pg_restore: error: corrupt" >&2; exit 1 ;; esac
exit 0
""",
    "psql": """\
for a; do q=$a; done
case $q in
  *alembic_version*) echo 0002 ;;
  *"FROM users"*) echo "2 users, 3 jobs, 3 artifacts, 1 audit events" ;;
  *"FROM realm"*) echo "${STUB_REALMS:-1}" ;;
  *user_entity*) echo 4 ;;
  *"object_key FROM transcript_artifacts"*) cat "$STUB_LOG/artifact_keys" 2>/dev/null || true ;;
  *) exit 1 ;;
esac
""",
}


@pytest.fixture
def env(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in STUBS.items():
        stub = bin_dir / name
        stub.write_text("#!/bin/sh\n" + body)
        stub.chmod(0o755)
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    pg_password = "pg-pass"  # nosec B105  # dummy secret file for stubbed tools
    kc_password = "kc-pass"  # nosec B105  # dummy secret file for stubbed tools
    minio_secret = "minio-secret-key"  # nosec B105  # dummy secret file for stubbed tools
    for name, value in {
        "postgres_password": pg_password,
        "kc_db_password": kc_password,
        "minio_access_key": "access-key",
        "minio_secret_key": minio_secret,
    }.items():
        (secrets / name).write_text(value)
    for name in ("backups", "log", "tmp", "journal"):
        (tmp_path / name).mkdir()
    return {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "BACKUP_DIR": str(tmp_path / "backups"),
        "BACKUP_SECRETS_DIR": str(secrets),
        "BACKUP_STATE_FILE": str(tmp_path / "status"),
        "BACKUP_AGE_RECIPIENTS": f"{KEY1}, {KEY2}",
        "BACKUP_KEYCLOAK_DB": "false",
        "BACKUP_INTERVAL_SECONDS": "86400",
        "BACKUP_JOURNAL_FILE": str(tmp_path / "journal" / "erasure-journal.jsonl"),
        "STUB_LOG": str(tmp_path / "log"),
        "STUB_FAIL": "",
        "TMPDIR": str(tmp_path / "tmp"),
        # macOS bsdtar would add AppleDouble `._*` entries to the archives (GNU tar
        # ignores the variable).
        "COPYFILE_DISABLE": "1",
    }


def _run(script, env, *args, stdin=b""):
    return subprocess.run(  # nosec B603 B607  # test: bash from PATH runs the repo's backup script
        ["bash", str(script), *args], env=env, input=stdin, capture_output=True, timeout=60
    )


def _files(env) -> list[str]:
    return sorted(os.listdir(env["BACKUP_DIR"]))


def _state(env) -> str:
    return pathlib.Path(env["BACKUP_STATE_FILE"]).read_text().split()[0]


def _wait_for(condition, timeout=20.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


# As root the probe runs initdb as the image's postgres user, which a test host may lack.
non_root = pytest.mark.skipif(os.geteuid() == 0, reason="the probe switches to postgres as root")


# --------------------------------------------------------------------------- #
# skriptor-backup
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("recipients", ["", "  ,  ", "not-an-age-key"])
def test_refuses_to_back_up_without_valid_recipients(env, recipients):
    env["BACKUP_AGE_RECIPIENTS"] = recipients
    result = _run(BACKUP, env, "once")
    assert result.returncode == 1
    assert b"BACKUP_AGE_RECIPIENTS" in result.stderr
    assert _files(env) == []
    assert not (pathlib.Path(env["STUB_LOG"]) / "pg_dump").exists()


def test_once_writes_one_encrypted_set(env):
    result = _run(BACKUP, env, "once")
    assert result.returncode == 0, result.stderr
    files = _files(env)
    assert [re.sub(TS_RE, "<ts>", f) for f in files] == [
        "minio-transcripts-<ts>.tar.zst.age",
        "whisperx-<ts>.dump.age",
    ]
    assert len({re.search(TS_RE, f).group() for f in files}) == 1  # one set, one timestamp
    root = pathlib.Path(env["BACKUP_DIR"])
    for name in files:
        assert (root / name).stat().st_mode & 0o077 == 0  # umask 077
        # Encrypted to every recipient, nothing else written.
        assert (root / name).read_bytes().startswith(f"AGE {KEY1} {KEY2}\n".encode())
    dump = (root / files[1]).read_text().splitlines()[1:]
    assert dump == ["DUMP:whisperx"]
    archive = (root / files[0]).read_bytes().split(b"\n", 1)[1]
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        names = [m.name for m in tar.getmembers() if m.isfile()]
    assert names == ["transcripts/transcripts/u1/j1/result.json"]
    assert _state(env) == "ok"
    assert b"backup ok" in result.stdout


def test_credentials_never_reach_argv(env):
    assert _run(BACKUP, env, "once").returncode == 0
    log = pathlib.Path(env["STUB_LOG"])
    # pg_dump gets the password from the environment (first field of the stub log).
    assert (log / "pg_dump").read_text().split()[0] == "pg-pass"
    assert "pg-pass" not in " ".join((log / "pg_dump").read_text().split()[1:])
    # mcli reads the MinIO keys from stdin.
    assert (log / "mcli.stdin").read_text().split() == ["access-key", "minio-secret-key"]
    assert "minio-secret-key" not in (log / "mcli").read_text()


def test_minio_client_config_lives_and_dies_with_the_staging_directory(env):
    # mcli saves the alias, keys included, in its config dir: not ~/.mcli for the
    # container's lifetime, but next to the staged objects, and removed with them.
    assert _run(BACKUP, env, "once").returncode == 0
    dirs = set((pathlib.Path(env["STUB_LOG"]) / "mcli.config_dirs").read_text().split())
    assert len(dirs) == 1  # alias and mirror share it
    cfg = pathlib.Path(dirs.pop())
    assert cfg.parent.parent == pathlib.Path(env["TMPDIR"])  # $TMPDIR/bucket.XXXXXX/.mcli
    assert not os.listdir(env["TMPDIR"])


def test_keycloak_db_is_backed_up_only_on_request(env):
    assert _run(BACKUP, env, "once").returncode == 0
    assert not any(f.startswith("keycloak-") for f in _files(env))
    env["BACKUP_KEYCLOAK_DB"] = "true"
    time.sleep(1.1)  # next set, next timestamp
    assert _run(BACKUP, env, "once").returncode == 0
    kc = [f for f in _files(env) if f.startswith("keycloak-")]
    assert len(kc) == 1
    calls = (pathlib.Path(env["STUB_LOG"]) / "pg_dump").read_text().splitlines()
    assert calls[-1] == "kc-pass -h keycloak-db -U keycloak -d keycloak -F c"


@pytest.mark.parametrize(
    ("fail", "missing", "kept"),
    [
        ("pg_dump:whisperx", "whisperx", "minio-transcripts"),
        ("mcli", "minio-transcripts", "whisperx"),
    ],
)
def test_a_failed_part_leaves_no_file_and_marks_the_run_failed(env, fail, missing, kept):
    env["STUB_FAIL"] = fail
    result = _run(BACKUP, env, "once")
    assert result.returncode == 1
    assert f"BACKUP FAILED: {missing}".encode() in result.stderr
    files = _files(env)
    assert not any(f.startswith(missing) for f in files)
    assert any(f.startswith(kept) for f in files)  # the other parts still run
    assert not [f for f in files if f.endswith(".part")]
    assert _state(env) == "failed"


def test_failed_encryption_leaves_no_partial_file(env):
    env["STUB_FAIL"] = "age"
    assert _run(BACKUP, env, "once").returncode == 1
    assert _files(env) == []
    assert not os.listdir(env["TMPDIR"])  # bucket staging removed


def test_retention_keeps_the_newest_complete_backups(env):
    root = pathlib.Path(env["BACKUP_DIR"])
    old = [f"whisperx-202601{d:02d}-000000.dump.age" for d in range(1, 16)]
    for name in old:
        (root / name).write_text("old")
    (root / "whisperx-20261231-000000.dump.age.part").write_text("partial")
    (root / "whisperx-20250101-000000.dump").write_text("plaintext from 0.2.0")
    result = _run(BACKUP, env, "once")
    assert result.returncode == 0, result.stderr
    dumps = sorted(f for f in _files(env) if f.endswith(".dump.age"))
    assert len(dumps) == 14
    assert dumps[:-1] == old[2:]  # the two oldest went, the new one is the newest
    # Partial and plaintext files never count and are never rotated by `once`...
    assert (root / "whisperx-20261231-000000.dump.age.part").exists()
    assert (root / "whisperx-20250101-000000.dump").exists()
    # ...but plaintext dumps are reported.
    assert b"unencrypted dumps" in result.stderr


@pytest.mark.parametrize("keep", [3, 1])
def test_retention_follows_backup_keep(env, keep):
    # BACKUP_KEEP (the app reads the same value): that many of each kind stay.
    env["BACKUP_KEEP"] = str(keep)
    for d in range(1, 6):
        _make_set(env, f"202601{d:02d}-030000", objects=_tar())
    assert _run(BACKUP, env, "once").returncode == 0
    files = _files(env)
    for prefix in ("whisperx-", "minio-transcripts-"):
        kept = [f for f in files if f.startswith(prefix)]
        assert len(kept) == keep, kept
    newest = max(f for f in files if f.startswith("whisperx-"))
    assert newest > "whisperx-20260105-030000.dump.age"  # the new set is among them


@pytest.mark.parametrize(
    ("name", "value"),
    [("BACKUP_KEEP", value) for value in ("0", "abc", "-1", "00", "010", "08", " 14")]
    + [("BACKUP_INTERVAL_SECONDS", value) for value in ("0", "1d", "-5", "086400")],
)
@pytest.mark.parametrize("mode", ["once", "run"])
def test_refuses_an_invalid_backup_keep_or_interval(env, name, value, mode):
    # "00" would keep no backup at all, and shell arithmetic reads "010" as octal. Empty
    # means the default, as in compose (${BACKUP_KEEP:-14}).
    _make_set(env, "20260101-030000", objects=_tar())
    env[name] = value
    result = _run(BACKUP, env, mode)
    assert result.returncode == 1
    assert name.encode() in result.stderr
    assert _files(env) == [
        "minio-transcripts-20260101-030000.tar.zst.age",
        "whisperx-20260101-030000.dump.age",
    ]  # nothing rotated
    assert not (pathlib.Path(env["STUB_LOG"]) / "pg_dump").exists()


def test_copies_the_erasure_journal_next_to_the_backups(env):
    journal = pathlib.Path(env["BACKUP_JOURNAL_FILE"])
    journal.write_text('{"kind": "user", "id": "00000000-0000-0000-0000-000000000001"}\n')
    assert _run(BACKUP, env, "once").returncode == 0
    copy = pathlib.Path(env["BACKUP_DIR"]) / "erasure-journal.jsonl"
    assert copy.read_text() == journal.read_text()
    # Readable for the operator's shell (make erasure-replay FILE=...) despite umask 077;
    # the encrypted sets stay private.
    assert stat.S_IMODE(copy.stat().st_mode) == 0o644
    dump = next(pathlib.Path(env["BACKUP_DIR"]).glob("whisperx-*.dump.age"))
    assert stat.S_IMODE(dump.stat().st_mode) == 0o600
    assert not (pathlib.Path(env["BACKUP_DIR"]) / ".erasure-journal.tmp").exists()
    # Not a backup kind: never rotated, never counted.
    assert len([f for f in _files(env) if f.endswith(".age")]) == 2


def test_no_journal_yet_is_not_an_error(env):
    assert _run(BACKUP, env, "once").returncode == 0
    assert "erasure-journal.jsonl" not in _files(env)


def _bucket_failed_after_complete_sets(env) -> tuple[list[str], list[str]]:
    # 14 complete sets, then 14 runs whose bucket part failed (MinIO down), then one
    # more such run. Rotating each kind on its own would now delete the app dump of
    # every complete set.
    complete = [f"202601{d:02d}-030000" for d in range(1, 15)]
    failed = [f"202602{d:02d}-030000" for d in range(1, 15)]
    for ts in complete:
        _make_set(env, ts, objects=_tar())
    for ts in failed:
        _make_set(env, ts)
    env["STUB_FAIL"] = "mcli"
    assert _run(BACKUP, env, "once").returncode == 1
    env["STUB_FAIL"] = ""
    return complete, failed


def test_retention_keeps_whole_complete_sets_while_one_part_keeps_failing(env):
    complete, failed = _bucket_failed_after_complete_sets(env)
    files = set(_files(env))
    for ts in complete:
        assert {f"whisperx-{ts}.dump.age", f"minio-transcripts-{ts}.tar.zst.age"} <= files
    # The app dumps of failed runs rotate among themselves: the oldest one went.
    assert f"whisperx-{failed[0]}.dump.age" not in files
    assert {f"whisperx-{ts}.dump.age" for ts in failed[1:]} <= files

    # The bucket works again: once a new complete set exists, the oldest complete set
    # is no longer among the 14 newest and goes as a whole.
    time.sleep(1.1)  # next set, next timestamp
    assert _run(BACKUP, env, "once").returncode == 0
    files = set(_files(env))
    assert not any(complete[0] in f for f in files)
    assert {f"minio-transcripts-{ts}.tar.zst.age" for ts in complete[1:]} <= files
    assert len([f for f in files if f.startswith("minio-")]) == 14


def test_run_loop_cleans_up_and_stops_on_sigterm(env):
    root = pathlib.Path(env["BACKUP_DIR"])
    (root / "whisperx-20261231-000000.dump.age.part").write_text("killed run")
    # Staged objects of a run that was SIGKILLed (docker stop timeout).
    leftover = pathlib.Path(env["TMPDIR"]) / "bucket.Ab12Cd" / "transcripts"
    leftover.mkdir(parents=True)
    (leftover / "result.json").write_text("{}")
    proc = subprocess.Popen(  # nosec B603 B607  # test: bash from PATH runs the repo's backup script
        ["bash", str(BACKUP), "run"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 20
        while not pathlib.Path(env["BACKUP_STATE_FILE"]).exists():
            assert proc.poll() is None, proc.communicate()
            assert time.monotonic() < deadline, "first run did not finish"
            time.sleep(0.1)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
    finally:
        proc.kill()
        proc.communicate()
    assert not [f for f in _files(env) if f.endswith(".part")]
    assert not os.listdir(env["TMPDIR"])
    assert _state(env) == "ok"


@pytest.mark.parametrize(
    ("mode", "sig", "group", "status"),
    [
        ("run", signal.SIGTERM, False, 0),  # docker stop: TERM to PID 1 only
        ("once", signal.SIGTERM, False, 1),
        ("once", signal.SIGINT, True, 1),  # Ctrl-C in `docker compose exec`
    ],
)
def test_stopping_during_the_bucket_copy_leaves_no_plaintext(env, mode, sig, group, status):
    env["STUB_MIRROR_SECONDS"] = "2"
    log = pathlib.Path(env["STUB_LOG"])
    proc = subprocess.Popen(  # nosec B603 B607  # test: bash from PATH runs the repo's backup script
        ["bash", str(BACKUP), mode],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        _wait_for(lambda: (log / "mirroring").exists() or proc.poll() is not None)
        assert proc.poll() is None, proc.communicate()
        if group:
            os.killpg(proc.pid, sig)
        else:
            proc.send_signal(sig)
            # The copy keeps running; the script must not clean up before it is done,
            # or the copy writes plaintext objects into a directory nobody removes.
            _wait_for(lambda: (log / "mirrored").exists())
        assert proc.wait(timeout=20) == status
    finally:
        proc.kill()
        proc.communicate()
    assert not os.listdir(env["TMPDIR"])
    assert not [f for f in _files(env) if f.startswith("minio-")]  # the run stopped there
    assert not pathlib.Path(env["BACKUP_STATE_FILE"]).exists()


@pytest.mark.parametrize(
    ("state", "age", "healthy"),
    [
        (None, 0, False),
        ("ok", 60, True),
        ("failed", 60, False),
        ("ok", 2 * 86400 + 3600 - 60, True),
        ("ok", 2 * 86400 + 3600 + 60, False),
    ],
)
def test_health(env, state, age, healthy):
    if state:
        pathlib.Path(env["BACKUP_STATE_FILE"]).write_text(f"{state} {int(time.time()) - age}\n")
    assert (_run(BACKUP, env, "health").returncode == 0) is healthy


# --------------------------------------------------------------------------- #
# restore-probe
# --------------------------------------------------------------------------- #


def _tar(*names: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name in names:
            data = b"{}"
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _make_set(env, ts, *, app=b"APPDUMP", keycloak=None, objects=None):
    root = pathlib.Path(env["BACKUP_DIR"])
    if app is not None:
        (root / f"whisperx-{ts}.dump.age").write_bytes(b"AGE x\n" + app)
    if keycloak is not None:
        (root / f"keycloak-{ts}.dump.age").write_bytes(b"AGE x\n" + keycloak)
    if objects is not None:
        (root / f"minio-transcripts-{ts}.tar.zst.age").write_bytes(b"AGE x\n" + objects)


def _artifacts(env, *keys):
    (pathlib.Path(env["STUB_LOG"]) / "artifact_keys").write_text("".join(k + "\n" for k in keys))


@non_root
def test_probe_restores_the_newest_complete_set(env):
    _make_set(env, "20260101-030000", objects=_tar("transcripts/transcripts/u1/j1/result.json"))
    _make_set(env, "20260102-030000")  # bucket part failed in that run
    _artifacts(env, "transcripts/u1/j1/result.json", "transcripts/u1/j0/result.json")
    result = _run(PROBE, env, stdin=b"GOODKEY\n")
    out = result.stdout.decode()
    assert result.returncode == 0, result.stderr
    assert "Skipped newer incomplete set(s): 20260102-030000" in out
    assert "backup set 20260101-030000" in out
    assert "revision 0002; 2 users, 3 jobs, 3 artifacts, 1 audit events" in out
    assert "Keycloak database      -   not part of this set" in out
    assert "1 objects; 1 of 2 artifact files missing" in out
    assert out.rstrip().endswith("RESTORE PROBE OK: set 20260101-030000")
    assert not os.listdir(env["TMPDIR"])  # scratch directory and key copy removed
    assert "stop" in (pathlib.Path(env["STUB_LOG"]) / "pg_ctl").read_text()


@non_root
def test_probe_checks_the_keycloak_database_when_backed_up(env):
    env["BACKUP_KEYCLOAK_DB"] = "true"
    _make_set(env, "20260101-030000", keycloak=b"KCDUMP", objects=_tar())
    _make_set(env, "20260102-030000", objects=_tar())  # no Keycloak dump: incomplete
    result = _run(PROBE, env, stdin=b"GOODKEY\n")
    assert result.returncode == 0, result.stderr
    assert b"OK  1 realms, 4 users" in result.stdout
    assert b"set 20260101-030000" in result.stdout
    env["STUB_REALMS"] = "0"
    result = _run(PROBE, env, stdin=b"GOODKEY\n")
    assert result.returncode == 1
    assert b"RESTORE PROBE FAILED: Keycloak database: no realm" in result.stderr


@non_root
@pytest.mark.parametrize(
    ("stdin", "args", "app", "objects", "message"),
    [
        (b"", (), b"APPDUMP", True, "no age identity on stdin"),
        (b"WRONGKEY\n", (), b"APPDUMP", True, "app database: whisperx-20260101-030000.dump.age"),
        (b"GOODKEY\n", (), b"CORRUPT", True, "does not decrypt or restore"),
        (b"GOODKEY\n", (), b"APPDUMP", False, "no complete backup set"),
        (b"GOODKEY\n", ("20260101-030000",), b"APPDUMP", False, "is missing"),
        (b"GOODKEY\n", ("20260101-03000; x",), b"APPDUMP", True, "not a backup timestamp"),
    ],
)
def test_probe_failures(env, stdin, args, app, objects, message):
    _make_set(env, "20260101-030000", app=app, objects=_tar() if objects else None)
    result = _run(PROBE, env, *args, stdin=stdin)
    assert result.returncode == 1
    failure = result.stderr.decode().splitlines()[-1]
    assert failure.startswith("RESTORE PROBE FAILED: ") and message in failure, failure
    assert b"RESTORE PROBE OK" not in result.stdout
    assert not os.listdir(env["TMPDIR"])


@non_root
def test_probe_finds_the_last_complete_set_after_a_series_of_failed_bucket_parts(env):
    complete, _ = _bucket_failed_after_complete_sets(env)
    result = _run(PROBE, env, stdin=b"GOODKEY\n")
    assert result.returncode == 0, result.stderr
    assert f"RESTORE PROBE OK: set {complete[-1]}".encode() in result.stdout


@non_root
def test_probe_reads_what_the_backup_wrote(env):
    # Naming contract between both scripts: a set from `once` is found and probed.
    assert _run(BACKUP, env, "once").returncode == 0
    _artifacts(env, "transcripts/u1/j1/result.json")
    result = _run(PROBE, env, stdin=b"GOODKEY\n")
    assert result.returncode == 0, result.stderr
    assert b"1 objects; 0 of 1 artifact files missing" in result.stdout


def _days_ago(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).strftime("%Y%m%d-%H%M%S")


@non_root
@pytest.mark.parametrize(
    ("age", "config", "window"),
    [
        (30, {}, 21),  # 14 daily sets plus 7 days
        (20, {}, None),
        (30, {"ERASURE_JOURNAL_DAYS": "60"}, None),
        (400, {"ERASURE_JOURNAL_DAYS": "365"}, 365),
        (30, {"BACKUP_KEEP": "30"}, None),  # 37 days
        (5, {"BACKUP_KEEP": "6", "BACKUP_INTERVAL_SECONDS": "3600"}, None),  # 1 + 7 days
        (9, {"BACKUP_KEEP": "6", "BACKUP_INTERVAL_SECONDS": "3600"}, 8),
    ],
)
def test_probe_warns_when_the_set_is_older_than_the_erasure_journal(env, age, config, window):
    # Deletions made soon after such a set have already left the journal: restoring it
    # would bring them back without erasure-replay deleting them again.
    env.update(ERASURE_JOURNAL_DAYS="0", BACKUP_KEEP="14", BACKUP_INTERVAL_SECONDS="86400")
    env.update(config)
    ts = _days_ago(age)
    _make_set(env, ts, objects=_tar())
    result = _run(PROBE, env, stdin=b"GOODKEY\n")
    out = result.stdout.decode()
    assert result.returncode == 0, result.stderr  # a warning, the set restores
    assert out.rstrip().endswith(f"RESTORE PROBE OK: set {ts}")
    # The same window as the app's (backend/app/config.py).
    app = settings.model_copy(
        update={
            "erasure_journal_days": int(env["ERASURE_JOURNAL_DAYS"]),
            "backup_keep": int(env["BACKUP_KEEP"]),
            "backup_interval_seconds": int(env["BACKUP_INTERVAL_SECONDS"]),
        }
    )
    if window is None:
        assert "WARNING" not in out
        assert app.erasure_journal_keep_days >= age
    else:
        assert app.erasure_journal_keep_days == window
        assert (
            f"WARNING: set {ts} is {age} days old, but the erasure journal keeps a deletion"
            f" for {window} days only." in out
        )


# --------------------------------------------------------------------------- #
# Compose wiring and image
# --------------------------------------------------------------------------- #


def test_compose_runs_the_backup_image_with_its_inputs():
    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text())
    svc = compose["services"]["pg-backup"]
    assert svc["profiles"] == ["backup"]
    assert svc["build"]["context"] == "./backup"
    assert svc["image"].startswith("skriptor/backup:")
    for key in (
        "BACKUP_AGE_RECIPIENTS",
        "BACKUP_KEYCLOAK_DB",
        "BACKUP_INTERVAL_SECONDS",
        "BACKUP_KEEP",
        "ERASURE_JOURNAL_DAYS",  # restore-probe's journal window
    ):
        assert key in svc["environment"], key
    # The owner, not POSTGRES_APP_USER: the dump needs every table.
    assert svc["environment"]["POSTGRES_USER"] == "${POSTGRES_USER:-whisperx}"
    # The bucket is read with the app's service user under the names the script reads,
    # never with the MinIO root credentials.
    secrets = {s if isinstance(s, str) else (s["source"], s["target"]) for s in svc["secrets"]}
    assert secrets == {
        "postgres_password",
        "kc_db_password",
        ("minio_app_access_key", "minio_access_key"),
        ("minio_app_secret_key", "minio_secret_key"),
    }
    assert svc["volumes"] == ["./backups:/backups", "erasurejournal:/journal:ro"]
    # Read-only rootfs: the staged bucket copy (TMPDIR) and the status file
    # (BACKUP_STATE_FILE default) live on tmpfs, so a hard kill leaves no plaintext.
    script = BACKUP.read_text()
    assert "STATE_FILE=${BACKUP_STATE_FILE:-/var/tmp/" in script
    assert "JOURNAL=${BACKUP_JOURNAL_FILE:-/journal/erasure-journal.jsonl}" in script
    assert "KEEP=${BACKUP_KEEP:-14}" in script
    assert svc["read_only"] is True
    assert set(svc["tmpfs"]) == {"/tmp", "/var/tmp"}  # noqa: S108  # nosec B108  # compose config value, no file access
    assert svc["healthcheck"]["test"] == ["CMD", "skriptor-backup", "health"]
    assert svc["healthcheck"]["retries"] == 1  # the state file does not flap
    # Room for the running step to finish, so the trap removes the staged objects.
    assert svc["stop_grace_period"] == "1m"
    # The bucket must exist before the first run.
    assert svc["depends_on"]["minio-init"]["condition"] == "service_completed_successfully"


def test_backup_image_installs_the_scripts():
    dockerfile = (REPO / "backup" / "Dockerfile").read_text()
    assert "apk add --no-cache age minio-client" in dockerfile
    assert "skriptor-backup.sh /usr/local/bin/skriptor-backup" in dockerfile
    assert "restore-probe.sh /usr/local/bin/restore-probe" in dockerfile
    assert 'CMD ["skriptor-backup", "run"]' in dockerfile
    # docker stop sends TERM like to any service, not the base image's SIGINT (which
    # bash treats specially while a command runs).
    assert "\nSTOPSIGNAL SIGTERM\n" in dockerfile
