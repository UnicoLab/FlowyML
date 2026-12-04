"""Alembic migration environment configuration.

This module configures the Alembic migration environment for FlowyML.
It reads the database URL from the FLOWYML_DATABASE_URL environment variable.
"""

import os
from logging.config import fileConfig

from sqlalchemy import URL, engine_from_config, pool

from alembic import context

# this is the Alembic Config object
config = context.config

# Interpret the config file for Python logging.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

if not config.get_main_option("sqlalchemy.url"):
    database_url = os.getenv("FLOWYML_DATABASE_URL")
    if not database_url:
        from flowyml.utils.config import get_config

        database_url = URL.create("sqlite", database=str(get_config().metadata_db.resolve())).render_as_string()
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))

# Import metadata for autogenerate support
from flowyml.storage.sql import SQLMetadataStore  # noqa: E402
from flowyml.storage.legacy_schema import schema_transaction  # noqa: E402

# Load the schema without creating tables or migrating data in Alembic's target.
_temp_store = SQLMetadataStore(db_url="sqlite://")
target_metadata = _temp_store.metadata
_temp_store.engine.dispose()


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL and not an Engine,
    though an Engine is acceptable here as well. By skipping the Engine
    creation we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.
    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    sqlite = context.get_context().dialect.name == "sqlite"
    if sqlite:
        context.execute("PRAGMA foreign_keys=OFF")
        context.execute("BEGIN IMMEDIATE")
    with context.begin_transaction():
        context.run_migrations()
    if sqlite:
        context.execute("COMMIT")
        context.execute("PRAGMA foreign_keys=ON")


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine and associate a
    connection with the context.
    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with schema_transaction(connectable) as connection:
        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
