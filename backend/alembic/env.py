"""Alembic environment — uses the app's sync engine URL and metadata."""

from __future__ import annotations

from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

# Import models so their tables are registered on Base.metadata.
import app.models  # noqa: F401,E402
from alembic import context
from app.config import settings
from app.db import Base
from app.db_roles import provision_app_role

config = context.config
config.set_main_option("sqlalchemy.url", settings.database_url_sync)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=settings.database_url_sync,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        # Migrations rewrite e-mail addresses (0006): keep them out of error texts.
        hide_parameters=True,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
            # Optional least-privilege role for api, maintenance and the workers,
            # (re)created by the owner in the same transaction, so the tables of this
            # upgrade are granted before they start. Online only: offline --sql output
            # must never carry it.
            if settings.postgres_app_user:
                provision_app_role(
                    connection, settings.postgres_app_user, settings.postgres_app_password
                )


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
