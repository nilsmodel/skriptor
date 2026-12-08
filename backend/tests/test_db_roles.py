"""Optional least-privilege runtime role (app/db_roles.py, POSTGRES_APP_USER): row access
only, no DDL or superuser powers; provisioned by every online ``alembic upgrade``."""

from __future__ import annotations

import io
import pathlib
import uuid

import pytest
from alembic.config import Config
from sqlalchemy import URL, create_engine, func, select, text
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from alembic import command
from app.config import settings
from app.db_roles import check_app_role, provision_app_role
from app.models import (
    AppRole,
    ArtifactKind,
    AuditEvent,
    IdentityProvider,
    Job,
    JobStatus,
    TranscriptArtifact,
    User,
)

APP_USER = "skriptor_app_test"
APP_PW = "app-role-test-pw-0123456789"  # noqa: S105 — throwaway test credential
OWNER = "whisperx"  # tests/conftest.py


def _engine(user: str, password: str):
    url = URL.create(
        "postgresql+psycopg",
        username=user,
        password=password,
        host=settings.postgres_host,
        port=settings.postgres_port,
        database=settings.postgres_db,
    )
    return create_engine(url, poolclass=NullPool)


def _drop_roles(*names: str) -> None:
    eng = _engine(settings.postgres_user, settings.postgres_password)
    with eng.begin() as conn:
        for name in names:
            if conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :n"), {"n": name}).first():
                # Constant role names of these tests; DDL takes identifiers, no parameters.
                # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
                conn.execute(text(f'DROP OWNED BY "{name}"'))
                # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
                conn.execute(text(f'DROP ROLE "{name}"'))
    eng.dispose()


# APP_PW: the throwaway role's password in the test database.
# nosemgrep: python.lang.security.audit.hardcoded-password-default-argument.hardcoded-password-default-argument
def _provision(user: str = APP_USER, password: str = APP_PW) -> None:
    eng = _engine(settings.postgres_user, settings.postgres_password)
    with eng.begin() as conn:
        provision_app_role(conn, user, password)
    eng.dispose()


@pytest.fixture
def app_engine():
    _provision()
    eng = _engine(APP_USER, APP_PW)
    yield eng
    eng.dispose()
    _drop_roles(APP_USER)


# ---- Input checks (pure) -------------------------------------------------
@pytest.mark.unit
@pytest.mark.parametrize("name", ["skriptor_app", "app", "_x1", "a" * 63])
def test_check_accepts_plain_role_names(name):
    check_app_role(name, APP_PW, OWNER)


@pytest.mark.unit
@pytest.mark.parametrize(
    "name",
    ["", "Skriptor", "app-role", "app@db", "app:pw", "1app", "pg_app", "a" * 64, "app role"],
)
def test_check_rejects_names_unfit_for_url_or_reserved(name):
    with pytest.raises(ValueError, match="POSTGRES_APP_USER"):
        check_app_role(name, APP_PW, OWNER)


@pytest.mark.unit
def test_check_rejects_owner_and_short_password_without_echoing_it():
    with pytest.raises(ValueError, match="differ from the owner"):
        check_app_role(OWNER, APP_PW, OWNER)
    with pytest.raises(ValueError, match="postgres_app_password") as exc:
        check_app_role(APP_USER, "short-secret-15", OWNER)
    assert "short-secret-15" not in str(exc.value)


# ---- Grants against real Postgres ----------------------------------------
def test_app_role_reads_and_writes_rows_of_every_table(app_engine):
    """What api, worker and the CLI do: plain row access, FK cascades included."""
    with Session(app_engine) as db:
        user = User(
            email=f"{uuid.uuid4().hex[:8]}@example.com",
            identity_provider=IdentityProvider.local,
            app_role=AppRole.user,
        )
        db.add(user)
        db.flush()
        job = Job(user_id=user.id, input_key="uploads/x/source.wav", params={})
        db.add(job)
        db.flush()
        db.add(TranscriptArtifact(job_id=job.id, kind=ArtifactKind.txt, object_key="k", bytes=1))
        event = AuditEvent(event_type="login_success", actor_user_id=user.id, source_ip="192.0.2.1")
        db.add(event)
        db.commit()

        job.status = JobStatus.succeeded
        event.source_ip = None  # audit rows stay updatable (pseudonymisation, retention)
        db.commit()
        assert db.scalar(select(Job.status).where(Job.id == job.id)) == JobStatus.succeeded

        db.delete(user)  # cascades to jobs and artifacts
        db.execute(AuditEvent.__table__.delete().where(AuditEvent.id == event.id))
        db.commit()
        assert db.scalar(select(func.count()).select_from(TranscriptArtifact)) == 0
        assert db.scalar(text("SELECT version_num FROM alembic_version"))


def test_app_role_has_row_access_on_every_app_table(app_engine):
    """Tables of later migrations too (runtime settings, retention runs, erasure
    journal): the maintenance service and the erasure paths need plain DML on them."""
    from app.db import Base

    with app_engine.connect() as conn:
        for table in Base.metadata.sorted_tables:
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert conn.execute(
                    text("SELECT has_table_privilege(current_user, :t, :p)"),
                    {"t": table.name, "p": priv},
                ).scalar_one(), (table.name, priv)
            assert not conn.execute(
                text("SELECT has_table_privilege(current_user, :t, 'TRUNCATE')"),
                {"t": table.name},
            ).scalar_one(), table.name


@pytest.mark.parametrize(
    "stmt",
    [
        "TRUNCATE audit_events",
        "DROP TABLE users",
        "ALTER TABLE users ADD COLUMN evil int",
        "CREATE TABLE evil (id int)",
        "UPDATE alembic_version SET version_num = version_num",
        "DELETE FROM alembic_version",
        "COPY (SELECT 1) TO PROGRAM 'true'",
        "SELECT pg_read_file('PG_VERSION')",
        "CREATE ROLE evil",
        f"ALTER ROLE {APP_USER} SUPERUSER",
    ],
)
def test_app_role_is_denied_ddl_and_superuser_powers(app_engine, stmt):
    with app_engine.connect() as conn, pytest.raises(ProgrammingError) as exc:
        conn.execute(text(stmt))
    assert exc.value.orig.sqlstate == "42501"  # insufficient_privilege


def test_reprovision_rotates_password_and_resets_grants(app_engine):
    owner = _engine(settings.postgres_user, settings.postgres_password)
    with owner.begin() as conn:  # drift: someone granted more by hand
        # The constant test role; GRANT takes identifiers, no bind parameters.
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
        conn.execute(text(f"GRANT TRUNCATE ON audit_events TO {APP_USER}"))
    owner.dispose()

    _provision(password="rotated-app-role-pw-0123")  # nosec B106  # throwaway role in the test database
    with pytest.raises(OperationalError):
        app_engine.connect().close()  # old password
    rotated = _engine(APP_USER, "rotated-app-role-pw-0123")
    with rotated.connect() as conn, pytest.raises(ProgrammingError):
        conn.execute(text("TRUNCATE audit_events"))
    rotated.dispose()


def test_refuses_privileged_or_member_roles_and_changes_nothing():
    owner = _engine(settings.postgres_user, settings.postgres_password)
    with owner.begin() as conn:
        conn.execute(text("CREATE ROLE wx_test_super SUPERUSER LOGIN"))
        conn.execute(text("CREATE ROLE wx_test_member LOGIN"))
        conn.execute(text("GRANT pg_read_server_files TO wx_test_member"))
    owner.dispose()
    try:
        for name in ("wx_test_super", "wx_test_member"):
            with pytest.raises(ValueError, match="refusing"):
                _provision(user=name)
        with pytest.raises(ValueError, match="differ from the owner"):
            _provision(user=settings.postgres_user)
        # The refused calls rolled back: no grants on the tables for either role.
        owner = _engine(settings.postgres_user, settings.postgres_password)
        with owner.connect() as conn:
            granted = conn.execute(
                text(
                    "SELECT count(*) FROM information_schema.role_table_grants"
                    " WHERE grantee IN ('wx_test_super', 'wx_test_member')"
                )
            ).scalar_one()
        owner.dispose()
        assert granted == 0
    finally:
        _drop_roles("wx_test_super", "wx_test_member")


# ---- Wiring in alembic/env.py --------------------------------------------
def _alembic_config(buf: io.StringIO | None = None) -> Config:
    cfg = Config(output_buffer=buf) if buf else Config()
    cfg.set_main_option(
        "script_location", str(pathlib.Path(__file__).resolve().parents[1] / "alembic")
    )
    return cfg


def test_alembic_upgrade_provisions_the_role_online_only(monkeypatch):
    monkeypatch.setattr(settings, "postgres_app_user", APP_USER)
    monkeypatch.setattr(settings, "postgres_app_password", APP_PW)
    try:
        buf = io.StringIO()
        command.upgrade(_alembic_config(buf), "head", sql=True)
        assert "CREATE TABLE users" in buf.getvalue()
        assert APP_USER not in buf.getvalue()  # offline SQL never carries the role

        command.upgrade(_alembic_config(), "head")  # nothing to migrate, role still provisioned
        eng = _engine(APP_USER, APP_PW)
        with eng.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM users")).scalar_one() == 0
        eng.dispose()
    finally:
        _drop_roles(APP_USER)
