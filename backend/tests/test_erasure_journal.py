"""Erasure journal (app/privacy/journal.py, decision D14, T87-16): every deleted
account and job is recorded as a UUID in the same transaction as the deletion,
mirrored to a file outside the database, pruned after the backup window, and
replayed after a restore: what a restored dump brought back is deleted again.
Also the backup settings around it (BACKUP_KEEP, the pg-backup sidecar)."""

from __future__ import annotations

import io
import json
import os
import pathlib
import re
import subprocess
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import yaml
from sqlalchemy import create_engine, select, text

from alembic import command
from alembic.config import Config
from app.audit import ERASURE_REPLAYED, USER_DELETION_REQUESTED
from app.config import Settings, settings
from app.db import SyncSessionLocal
from app.manage import main as manage
from app.models import AppRole, AuditEvent, ErasureJournal, Job, JobStatus, User
from app.privacy import erasure, journal

_ROOT = pathlib.Path(__file__).resolve().parents[2]
UPLOADS = settings.minio_bucket_uploads
TRANSCRIPTS = settings.minio_bucket_transcripts
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _entry(kind="user", subject=None, ts=T0) -> journal.Entry:
    return journal.Entry(kind=kind, subject_id=subject or uuid.uuid4(), ts=ts)


# ---- file format (unit) ---------------------------------------------------------------
@pytest.mark.unit
def test_lines_round_trip_and_carry_uuids_only():
    entry = _entry("job")
    line = journal.to_line(entry)
    assert json.loads(line) == {"ts": T0.isoformat(), "kind": "job", "id": str(entry.subject_id)}
    assert journal.parse_lines([line]) == ([entry], 0)


@pytest.mark.unit
def test_parse_drops_duplicates_and_counts_bad_lines():
    sid = uuid.uuid4()
    lines = [
        journal.to_line(_entry("user", sid, T0 + timedelta(hours=1))),
        journal.to_line(_entry("user", sid, T0)),  # the earliest time wins
        journal.to_line(_entry("job", sid, T0)),  # same UUID, other kind: kept
        "",
        '{"ts": "2026-12-01T12:00:00+00:00", "kind": "user", "id": "not-a-uuid"}',
        '{"ts": "2026-12-01T12:00:00+00:00", "kind": "file", "id": "' + str(sid) + '"}',
        '{"ts": "2026-12-01T12:00:00+00:00", "kind": "us',  # cut off by a copy
        "[]",
    ]
    entries, bad = journal.parse_lines(lines)
    assert bad == 4
    assert {(e.kind, e.subject_id, e.ts) for e in entries} == {("user", sid, T0), ("job", sid, T0)}


@pytest.mark.unit
def test_naive_times_are_read_as_utc():
    line = json.dumps({"ts": "2026-12-01T12:00:00", "kind": "user", "id": str(uuid.uuid4())})
    (entry,), _ = journal.parse_lines([line])
    assert entry.ts == T0


@pytest.mark.unit
def test_rewrite_is_atomic_and_not_world_readable(tmp_path):
    path = tmp_path / journal.FILE_NAME
    with journal._open_append(path) as f:
        f.write("old\n")
    journal._rewrite(path, [_entry()])
    assert len(path.read_text().splitlines()) == 1
    assert oct(path.stat().st_mode & 0o777) == "0o640"
    assert [p.name for p in tmp_path.iterdir()] == [journal.FILE_NAME]  # no temp file left


@pytest.mark.unit
def test_backup_window_and_journal_period():
    s = Settings(backup_keep=14, backup_interval_seconds=86400)
    assert s.backup_window_days == 14
    assert s.erasure_journal_keep_days == 21  # + 7 days
    s = Settings(backup_keep=48, backup_interval_seconds=3600)
    assert s.backup_window_days == 2
    s = Settings(backup_keep=3, backup_interval_seconds=100000)
    assert s.backup_window_days == 4  # rounded up
    assert Settings(erasure_journal_days=120).erasure_journal_keep_days == 120


@pytest.mark.unit
def test_backup_keep_must_be_positive():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Settings(backup_keep=0)


# ---- compose: BACKUP_KEEP and the journal file (unit) --------------------------------------
def _compose() -> dict:
    return yaml.safe_load((_ROOT / "docker-compose.yml").read_text())


@pytest.mark.unit
@pytest.mark.parametrize(
    "name", ["BACKUP_KEEP", "BACKUP_INTERVAL_SECONDS", "ERASURE_JOURNAL_DAYS", "PRIVACY_URL"]
)
def test_backup_and_privacy_settings_reach_the_app_with_the_code_default(name):
    services = _compose()["services"]
    for svc in ("api", "migrate", "maintenance", "worker", "worker-gpu"):
        value = services[svc]["environment"][name]
        match = re.fullmatch(r"\$\{" + name + r":-(.*)\}", value)
        assert match, f"{svc}: {name}={value!r}"
        assert match.group(1) == str(Settings.model_fields[name.lower()].default)
    for example in (".env.example", ".env.subpath.example"):
        assert name in (_ROOT / example).read_text(), example


@pytest.mark.unit
def test_pg_backup_keeps_backup_keep_dumps_and_copies_the_journal():
    compose = _compose()
    svc = compose["services"]["pg-backup"]
    script = "\n".join(svc["command"])
    # Compose interpolates ${…} itself: the shell's arithmetic must be escaped as $$.
    assert "tail -n +$$((BACKUP_KEEP + 1))" in script
    assert "+15" not in script
    assert svc["environment"]["BACKUP_KEEP"] == "${BACKUP_KEEP:-14}"
    assert "erasurejournal:/journal:ro" in svc["volumes"]
    assert "./backups:/backups" in svc["volumes"]
    assert "/backups/erasure-journal.jsonl" in script
    assert "erasurejournal" in compose["volumes"]


def _shell(script: str) -> str:
    """The script as the container's shell gets it: $$ unescaped, compose defaults
    filled in."""
    script = re.sub(r"\$\{(\w+):-([^}]*)\}", lambda m: m.group(2), script)
    return script.replace("$$", "$")


@pytest.mark.unit
@pytest.mark.parametrize("keep", ["3", "1"])
def test_pg_backup_rotation_keeps_exactly_backup_keep(tmp_path, keep):
    script = _shell("\n".join(_compose()["services"]["pg-backup"]["command"]))
    rotate = next(line.strip() for line in script.splitlines() if "tail -n +" in line)
    for i in range(6):
        dump = tmp_path / f"whisperx-2026120{i}-000000.dump"
        dump.write_text("x")
        os.utime(dump, (1_700_000_000 + i, 1_700_000_000 + i))
    subprocess.run(  # noqa: S603 — fixed shell, the repo's own script line
        ["/bin/sh", "-c", rotate.replace("/backups", str(tmp_path))],
        env={**os.environ, "BACKUP_KEEP": keep},
        check=True,
    )
    left = sorted(p.name for p in tmp_path.iterdir())
    assert len(left) == int(keep)
    assert left[-1] == "whisperx-20261205-000000.dump"  # the newest stays


@pytest.mark.unit
@pytest.mark.parametrize("keep", ["0", "", "abc", "-1", "00", "010", "08"])
def test_pg_backup_refuses_an_invalid_backup_keep(keep):
    script = _shell("\n".join(_compose()["services"]["pg-backup"]["command"]))
    check = script[script.index('case "$BACKUP_KEEP"') : script.index("esac") + 4]
    out = subprocess.run(  # noqa: S603
        ["/bin/sh", "-c", check + "\necho ok"],
        env={**os.environ, "BACKUP_KEEP": keep},
        capture_output=True,
        text=True,
    )
    assert out.returncode == 1 and "ok" not in out.stdout


@pytest.mark.unit
@pytest.mark.parametrize("keep", ["14", "1", "100"])
def test_pg_backup_accepts_a_valid_backup_keep(keep):
    script = _shell("\n".join(_compose()["services"]["pg-backup"]["command"]))
    check = script[script.index('case "$BACKUP_KEEP"') : script.index("esac") + 4]
    out = subprocess.run(  # noqa: S603
        ["/bin/sh", "-c", check + "\necho ok"],
        env={**os.environ, "BACKUP_KEEP": keep},
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0 and out.stdout.strip() == "ok"


@pytest.mark.unit
def test_api_image_seeds_the_journal_directory_for_the_app_user():
    dockerfile = (_ROOT / "backend" / "Dockerfile").read_text()
    api_stage = dockerfile[dockerfile.index("AS api") : dockerfile.index("AS worker")]
    assert "/var/lib/skriptor/journal" in api_stage
    assert re.search(r"chown -R app:app [^\n]*/var/lib/skriptor", api_stage)


# ---- integration: entries written with the deletion ------------------------------------
def _entries() -> list[ErasureJournal]:
    with SyncSessionLocal() as db:
        return list(db.execute(select(ErasureJournal).order_by(ErasureJournal.id)).scalars())


def _subjects(kind: str) -> set[uuid.UUID]:
    return {e.subject_id for e in _entries() if e.kind == kind}


def _audit(event_type: str) -> list[AuditEvent]:
    with SyncSessionLocal() as db:
        return list(
            db.execute(
                select(AuditEvent)
                .where(AuditEvent.event_type == event_type)
                .order_by(AuditEvent.ts)
            ).scalars()
        )


def test_account_erasure_writes_a_journal_entry(create_user, create_job, fake_minio):
    user = create_user()
    create_job(user, status=JobStatus.succeeded)
    assert erasure.erase_user(user.id, by="admin").done
    assert _subjects("user") == {user.id}
    # Jobs went with the account: the account's entry covers them.
    assert _subjects("job") == set()


def test_pending_erasure_writes_no_entry_yet(create_user, create_job, fake_minio):
    user = create_user()
    create_job(user, status=JobStatus.running)
    assert not erasure.erase_user(user.id, by="admin").done
    assert _entries() == []


@pytest.mark.asyncio
async def test_job_delete_through_the_api_writes_a_journal_entry(
    client, create_user, create_job, login, csrf_headers, fake_minio
):
    user = create_user()
    job = create_job(user, status=JobStatus.succeeded)
    assert (await login(client, user)).status_code == 200
    r = await client.delete(f"/api/jobs/{job.id}", headers=csrf_headers(client))
    assert r.status_code == 204
    assert _subjects("job") == {job.id}


@pytest.mark.asyncio
async def test_failed_job_delete_writes_no_entry(
    client, create_user, create_job, login, csrf_headers, fake_minio
):
    user = create_user()
    job = create_job(user, status=JobStatus.succeeded)
    fake_minio.fail_prefixes.add(f"transcripts/{user.id}/")
    assert (await login(client, user)).status_code == 200
    r = await client.delete(f"/api/jobs/{job.id}", headers=csrf_headers(client))
    assert r.status_code == 503
    assert _entries() == []


def test_retention_job_deletion_writes_a_journal_entry(create_user, create_job, fake_minio):
    from app.models import RuntimeSettings
    from app.privacy.retention import run_retention

    with SyncSessionLocal() as db:
        db.get(RuntimeSettings, 1).retention_mode = "on"
        db.commit()
    user = create_user()
    old = datetime.now(UTC) - timedelta(days=400)
    job = create_job(user, status=JobStatus.failed, created_at=old, finished_at=old)
    result = run_retention(trigger="cli")
    assert result is not None and result.counts["failed_job_records"] == 1
    assert _subjects("job") == {job.id}


def test_a_second_deletion_of_the_same_subject_keeps_one_entry(create_user):
    sid = uuid.uuid4()
    with SyncSessionLocal() as db:
        db.execute(journal.entry_statement("user", sid))
        db.execute(journal.entry_statement("user", sid))
        db.commit()
    assert len(_entries()) == 1


# ---- integration: mirror and prune -----------------------------------------------------
def _add(kind: str, subject: uuid.UUID, ts: datetime, *, mirrored: bool = False) -> None:
    with SyncSessionLocal() as db:
        db.add(
            ErasureJournal(
                kind=kind, subject_id=subject, ts=ts, mirrored_at=ts if mirrored else None
            )
        )
        db.commit()


def test_mirror_appends_new_entries_once(tmp_path):
    path = tmp_path / journal.FILE_NAME
    a, b = uuid.uuid4(), uuid.uuid4()
    _add("user", a, T0)
    assert journal.mirror(path) == 1
    _add("job", b, T0 + timedelta(minutes=1))
    assert journal.mirror(path) == 1
    assert journal.mirror(path) == 0
    entries, bad = journal.read_entries(path)
    assert bad == 0 and [(e.kind, e.subject_id) for e in entries] == [("user", a), ("job", b)]
    assert all(e.mirrored_at is not None for e in _entries())


def test_mirror_writes_every_entry_again_when_the_file_is_gone(tmp_path):
    # The volume was lost or recreated: a file with only the newer deletions would
    # be of no use once pgdata is lost as well.
    path = tmp_path / journal.FILE_NAME
    a, b = uuid.uuid4(), uuid.uuid4()
    _add("user", a, T0)
    assert journal.mirror(path) == 1
    path.unlink()
    _add("job", b, T0 + timedelta(minutes=1))
    assert journal.mirror(path) == 2
    entries, bad = journal.read_entries(path)
    assert bad == 0 and [(e.kind, e.subject_id) for e in entries] == [("user", a), ("job", b)]
    assert journal.mirror(path) == 0


def test_mirror_without_a_directory_does_nothing(monkeypatch):
    monkeypatch.setattr(settings, "erasure_journal_dir", "")
    _add("user", uuid.uuid4(), T0)
    assert journal.mirror() == 0
    assert _entries()[0].mirrored_at is None


def test_prune_forgets_old_entries_in_table_and_file(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "backup_keep", 14)
    monkeypatch.setattr(settings, "backup_interval_seconds", 86400)
    monkeypatch.setattr(settings, "erasure_journal_days", 0)
    now = T0
    path = tmp_path / journal.FILE_NAME
    old_mirrored, old_unmirrored, recent = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _add("user", old_mirrored, now - timedelta(days=22), mirrored=True)
    _add("job", old_unmirrored, now - timedelta(days=22))  # not in the file yet: stays
    _add("job", recent, now - timedelta(days=20), mirrored=True)
    # The file has the old entry, a duplicate, and one the table lost in a restore.
    restored_away = uuid.uuid4()
    journal._rewrite(
        path,
        [
            _entry("user", old_mirrored, now - timedelta(days=22)),
            _entry("job", recent, now - timedelta(days=20)),
            _entry("job", recent, now - timedelta(days=20)),
            _entry("user", restored_away, now - timedelta(days=1)),
        ],
    )
    rows, lines = journal.prune(path, now=now)
    assert rows == 1
    assert lines == 2  # the old entry and the duplicate
    assert {e.subject_id for e in _entries()} == {old_unmirrored, recent}
    entries, _ = journal.read_entries(path)
    assert {e.subject_id for e in entries} == {recent, restored_away}


def test_journal_days_override_keeps_entries_longer(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "erasure_journal_days", 120)
    _add("user", uuid.uuid4(), T0 - timedelta(days=100), mirrored=True)
    assert journal.prune(tmp_path / journal.FILE_NAME, now=T0) == (0, 0)


# ---- integration: replay after a restore -------------------------------------------------
def _restore_user(user_id: uuid.UUID, email: str, *, role=AppRole.user) -> None:
    """What a restored dump does: the account is back, the journal row is not."""
    from app.models import IdentityProvider

    with SyncSessionLocal() as db:
        db.add(
            User(
                id=user_id,
                email=email,
                email_verified=True,
                identity_provider=IdentityProvider.local,
                app_role=role,
            )
        )
        db.execute(text("DELETE FROM erasure_journal"))
        db.commit()


def test_replay_erases_an_account_a_restore_brought_back(
    tmp_path, monkeypatch, create_user, create_job, fake_minio, capsys
):
    monkeypatch.setattr(settings, "erasure_journal_dir", str(tmp_path))
    user = create_user()
    create_job(user, status=JobStatus.succeeded)
    assert erasure.erase_user(user.id, by="self").done
    assert journal.mirror() == 1

    _restore_user(user.id, user.email)
    fake_minio.put_object(UPLOADS, f"uploads/{user.id}/{uuid.uuid4()}/source.wav")

    assert manage(["erasure-journal", "replay", "--dry-run"]) == 0
    assert "1 account(s), 0 job(s)" in capsys.readouterr().out
    with SyncSessionLocal() as db:
        assert db.get(User, user.id) is not None  # a dry run changes nothing

    assert manage(["erasure-journal", "replay"]) == 0
    with SyncSessionLocal() as db:
        assert db.get(User, user.id) is None
    assert not any(k[1].startswith(f"uploads/{user.id}/") for k in fake_minio.objects)
    # The table has the entry again (merged from the file, deleted again).
    assert _subjects("user") == {user.id}
    requested = [e for e in _audit(USER_DELETION_REQUESTED) if e.detail["target"] == str(user.id)]
    assert requested[-1].detail["by"] == "restore"
    (replayed,) = _audit(ERASURE_REPLAYED)
    assert replayed.detail == {
        "accounts_erased": 1,
        "accounts_pending": 0,
        "jobs_deleted": 0,
        "failed": 0,
    }

    # Idempotent: nothing left to do.
    assert manage(["erasure-journal", "replay"]) == 0
    assert len(_audit(ERASURE_REPLAYED)) == 1


def test_replay_deletes_a_job_with_its_objects(
    tmp_path, create_user, create_job, fake_minio, monkeypatch
):
    user = create_user()
    job = create_job(user, status=JobStatus.succeeded)
    fake_minio.put_object(TRANSCRIPTS, f"transcripts/{user.id}/{job.id}/result.txt")
    fake_minio.put_object(UPLOADS, job.input_key)
    export = tmp_path / "export.jsonl"
    export.write_text(journal.to_line(_entry("job", job.id)) + "\n")

    assert manage(["erasure-journal", "replay", "--file", str(export)]) == 0
    with SyncSessionLocal() as db:
        assert db.get(Job, job.id) is None
    assert fake_minio.objects == {}
    assert _subjects("job") == {job.id}


def test_replay_keeps_media_another_job_still_uses(create_user, create_job, fake_minio):
    user = create_user()
    key = f"uploads/{user.id}/{uuid.uuid4()}/source.wav"
    gone = create_job(user, status=JobStatus.succeeded, input_key=key)
    keep = create_job(user, status=JobStatus.succeeded, input_key=key)
    fake_minio.put_object(UPLOADS, key)
    journal.merge([_entry("job", gone.id)])
    result = journal.replay()
    assert result.jobs_deleted == 1
    assert (UPLOADS, key) in fake_minio.objects
    with SyncSessionLocal() as db:
        assert db.get(Job, keep.id) is not None


def test_replay_reads_an_export_from_stdin(create_user, fake_minio, monkeypatch):
    user = create_user()
    line = journal.to_line(_entry("user", user.id)) + "\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(line))
    assert manage(["erasure-journal", "replay", "--file", "-"]) == 0
    with SyncSessionLocal() as db:
        assert db.get(User, user.id) is None


def test_replay_leaves_the_last_admin_and_reports_it(create_user, fake_minio):
    admin = create_user(role=AppRole.admin)
    journal.merge([_entry("user", admin.id)])
    result = journal.replay()
    assert result.failed == 1 and not result.complete
    with SyncSessionLocal() as db:
        assert db.get(User, admin.id) is not None


def test_replay_of_an_account_with_a_running_job_stays_pending(create_user, create_job, fake_minio):
    user = create_user()
    create_job(user, status=JobStatus.running)
    journal.merge([_entry("user", user.id)])
    result = journal.replay()
    assert result.accounts_pending == 1 and not result.complete
    with SyncSessionLocal() as db:
        row = db.get(User, user.id)
        assert row.disabled and row.deletion_requested_by == "restore"


def test_export_then_replay_round_trip(tmp_path, create_user, fake_minio, capsys):
    user = create_user()
    assert erasure.erase_user(user.id, by="admin").done
    out = tmp_path / "before-restore.jsonl"
    assert manage(["erasure-journal", "export", "--output", str(out)]) == 0
    entries, bad = journal.read_entries(out)
    assert bad == 0 and [(e.kind, e.subject_id) for e in entries] == [("user", user.id)]

    _restore_user(user.id, user.email)
    assert manage(["erasure-journal", "replay", "--file", str(out)]) == 0
    with SyncSessionLocal() as db:
        assert db.get(User, user.id) is None


def test_replay_with_a_missing_file_fails(capsys):
    assert manage(["erasure-journal", "replay", "--file", "/nonexistent/journal.jsonl"]) == 1


def test_resurrected_subjects_are_reported(tmp_path, monkeypatch, create_user):
    monkeypatch.setattr(settings, "erasure_journal_dir", str(tmp_path))
    user = create_user()
    journal._rewrite(tmp_path / journal.FILE_NAME, [_entry("user", user.id)])
    assert journal.warn_if_resurrected() == 1


# ---- integration: admin settings and migration ---------------------------------------------
@pytest.mark.asyncio
async def test_admin_settings_report_the_backup_window(client, create_user, login, monkeypatch):
    monkeypatch.setattr(settings, "backup_keep", 30)
    monkeypatch.setattr(settings, "backup_interval_seconds", 86400)
    monkeypatch.setattr(settings, "erasure_journal_days", 0)
    admin = create_user(role=AppRole.admin)
    assert (await login(client, admin)).status_code == 200
    r = await client.get("/api/admin/settings")
    assert r.status_code == 200
    assert r.json()["backup"] == {
        "keep": 30,
        "interval_seconds": 86400,
        "window_days": 30,
        "journal_days": 37,
    }


def _alembic(action: str, revision: str) -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(_ROOT / "backend" / "alembic"))
    getattr(command, action)(cfg, revision)


def test_migration_0007_backfills_from_the_audit_log_and_downgrades(create_user):
    survivor = create_user()
    gone_user, gone_job = uuid.uuid4(), uuid.uuid4()
    engine = create_engine(settings.database_url_sync)
    try:
        _alembic("downgrade", "0006")
        with engine.begin() as conn:
            for event_type, detail in [
                ("user_deleted", {"target": str(gone_user), "by": "admin"}),
                ("user_deleted", {"target": str(gone_user), "by": "admin"}),  # twice
                ("user_deleted", {"target": str(survivor.id)}),  # exists: not deleted
                ("user_deleted", {"target": "not-a-uuid"}),
                ("job_deleted", {"job_id": str(gone_job)}),
                ("job_deleted", None),
            ]:
                conn.execute(
                    text(
                        "INSERT INTO audit_events (id, event_type, detail) "
                        "VALUES (gen_random_uuid(), :t, CAST(:d AS jsonb))"
                    ),
                    {"t": event_type, "d": json.dumps(detail) if detail else None},
                )
        _alembic("upgrade", "head")
        assert {(e.kind, e.subject_id) for e in _entries()} == {
            ("user", gone_user),
            ("job", gone_job),
        }
        # A replay-started erasure survives the downgrade as an admin one.
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE users SET deletion_requested_at = now(), "
                    "deletion_requested_by = 'restore' WHERE id = :id"
                ),
                {"id": survivor.id},
            )
        _alembic("downgrade", "0006")
        with engine.begin() as conn:
            assert (
                conn.execute(
                    text("SELECT deletion_requested_by FROM users WHERE id = :id"),
                    {"id": survivor.id},
                ).scalar_one()
                == "admin"
            )
            assert conn.execute(text("SELECT to_regclass('erasure_journal')")).scalar_one() is None
    finally:
        _alembic("upgrade", "head")
        engine.dispose()


def test_forget_takes_a_subject_out_of_table_and_file(tmp_path, monkeypatch, create_user):
    monkeypatch.setattr(settings, "erasure_journal_dir", str(tmp_path))
    kept, undone = uuid.uuid4(), create_user()
    _add("job", kept, T0, mirrored=True)
    _add("user", undone.id, T0, mirrored=True)
    journal._rewrite(tmp_path / journal.FILE_NAME, [_entry("job", kept), _entry("user", undone.id)])
    assert manage(["erasure-journal", "forget", "--id", str(undone.id)]) == 0
    assert {e.subject_id for e in _entries()} == {kept}
    entries, _ = journal.read_entries(tmp_path / journal.FILE_NAME)
    assert [e.subject_id for e in entries] == [kept]
    # The restored account stays: nothing left to replay for it.
    assert journal.replay().accounts == 0
    with SyncSessionLocal() as db:
        assert db.get(User, undone.id) is not None


@pytest.mark.unit
def test_forget_refuses_a_non_uuid():
    assert manage(["erasure-journal", "forget", "--id", "not-a-uuid"]) == 1
