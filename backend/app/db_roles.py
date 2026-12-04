"""Optional least-privilege database role for the runtime services (``POSTGRES_APP_USER``).

By default every service connects as ``POSTGRES_USER``, which the postgres image
creates as a superuser that owns all tables. With ``postgres_app_user`` set, the
migrate service (still the owner) calls :func:`provision_app_role` after every
online ``alembic upgrade``, in the same transaction: it creates the role or resets
its password and re-applies the grants. The role may read and write rows (SELECT,
INSERT, UPDATE, DELETE) and nothing else: no DDL, no TRUNCATE, no superuser powers
such as ``COPY ... TO PROGRAM`` or reading server files, and ``alembic_version``
read-only. api, maintenance and the workers then connect as that role
(docker-compose.yml).

Idempotent: it works on existing volumes (the image's init scripts only run on an
empty data directory), grants the tables of new migrations before the runtime
services start, and rotates the password when ``secrets/postgres_app_password`` changes.
"""

from __future__ import annotations

import re

from psycopg import sql
from sqlalchemy import Connection

MIN_PASSWORD_LEN = 16

# Lower-case letters, digits and "_": the name goes unencoded into the database URL
# (config.database_url_async) and must match the role libpq logs in with.
_ROLE_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")

# Re-applied in full on every run: whatever else was granted on the tables is dropped.
_GRANTS = (
    "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {role}",
    "REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {role}",
    "GRANT CONNECT ON DATABASE {db} TO {role}",
    "GRANT USAGE ON SCHEMA public TO {role}",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role}",
    "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {role}",
    # Alembic's bookkeeping is the owner's.
    "REVOKE INSERT, UPDATE, DELETE ON TABLE alembic_version FROM {role}",
)


def check_app_role(user: str, password: str, owner: str) -> None:
    """Raise ValueError if ``user``/``password`` cannot serve as the runtime role."""
    if not _ROLE_NAME.fullmatch(user) or user.startswith("pg_"):
        raise ValueError(
            "POSTGRES_APP_USER must be 1-63 lower-case letters, digits or '_' "
            "and must not start with 'pg_'"
        )
    if user == owner:
        raise ValueError("POSTGRES_APP_USER must differ from the owner POSTGRES_USER")
    if len(password) < MIN_PASSWORD_LEN:
        raise ValueError(
            f"secrets/postgres_app_password is missing or shorter than {MIN_PASSWORD_LEN} chars"
        )


def provision_app_role(conn: Connection, user: str, password: str) -> None:
    """Create or update ``user`` with row-level grants only, in the caller's transaction.

    ``conn`` must be connected as the owner of the schema (the migrate service).
    """
    raw = conn.connection.driver_connection  # the psycopg connection, same transaction
    with raw.cursor() as cur:
        cur.execute("SELECT current_user, current_database()")
        owner, db = cur.fetchone()
        check_app_role(user, password, owner)
        cur.execute(
            "SELECT r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication"
            " OR r.rolbypassrls"
            " OR EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member = r.oid)"
            " FROM pg_roles r WHERE r.rolname = %s",
            (user,),
        )
        row = cur.fetchone()
        if row and row[0]:
            # Never demote or reuse an operator's role silently.
            raise ValueError(
                f"refusing to use role {user!r} as POSTGRES_APP_USER: it has elevated "
                "attributes or is a member of other roles"
            )
        # Send only the SCRAM verifier, never the cleartext (server log, statement stats).
        verifier = raw.pgconn.encrypt_password(
            password.encode(), user.encode(), b"scram-sha-256"
        ).decode()
        role = sql.Identifier(user)
        cur.execute(
            sql.SQL("{} ROLE {} WITH LOGIN PASSWORD {}").format(
                sql.SQL("ALTER" if row else "CREATE"), role, sql.Literal(verifier)
            )
        )
        for stmt in _GRANTS:
            cur.execute(sql.SQL(stmt).format(db=sql.Identifier(db), role=role))
