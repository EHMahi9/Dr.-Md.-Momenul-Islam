from __future__ import annotations

import asyncio
from logging.config import fileConfig
import os
from pathlib import Path
import sys
from typing import Mapping, Optional

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

# Ensure backend/ root is importable regardless of current working directory.
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core.config import (
    DatabaseConfigSnapshot,
    resolve_database_config,
)
from app.core.database import (
    attach_sqlite_foreign_key_listener,
    configure_engine_options,
)
from app.models.schema import Base

config = context.config

if config.config_file_name is not None and not config.attributes.get("skip_logging_config", False):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _resolve_alembic_database_config() -> DatabaseConfigSnapshot:
    """
    Resolves database URL, PostgreSQL verify-full TLS policy, and B1 timeouts
    from explicit Alembic config attributes/main options or process environment.
    """
    attr_env = config.attributes.get("environ")
    env_map: dict[str, str] = dict(attr_env) if isinstance(attr_env, Mapping) else dict(os.environ)

    configured_url = (config.get_main_option("sqlalchemy.url") or "").strip()
    if configured_url:
        env_map["DATABASE_URL"] = configured_url

    return resolve_database_config(
        env=env_map.get("ENVIRONMENT"),
        database_url=env_map.get("DATABASE_URL"),
        db_ssl_mode=env_map.get("DB_SSL_MODE"),
        db_ssl_root_cert=env_map.get("DB_SSL_ROOT_CERT"),
    )


def _configure_alembic_context(connection_or_url, *, offline: bool = False) -> None:
    kwargs = dict(
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
    )
    if offline:
        context.configure(
            url=connection_or_url,
            literal_binds=True,
            dialect_opts={"paramstyle": "named"},
            **kwargs,
        )
    else:
        context.configure(
            connection=connection_or_url,
            **kwargs,
        )


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode without opening a live DB connection."""
    db_cfg = _resolve_alembic_database_config()
    _configure_alembic_context(db_cfg.normalized_url, offline=True)
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    _configure_alembic_context(connection, offline=False)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations(db_cfg: Optional[DatabaseConfigSnapshot] = None) -> None:
    cfg = db_cfg or _resolve_alembic_database_config()
    engine_opts = configure_engine_options(cfg.normalized_url, db_config=cfg)
    # Use NullPool for short-lived migration CLI executions so connections close cleanly.
    for pool_kw in ("pool_size", "max_overflow", "pool_timeout"):
        engine_opts.pop(pool_kw, None)
    engine_opts["poolclass"] = pool.NullPool

    connectable = create_async_engine(cfg.normalized_url, **engine_opts)
    attach_sqlite_foreign_key_listener(connectable)
    try:
        async with connectable.connect() as connection:
            await connection.run_sync(do_run_migrations)
    finally:
        await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode using verified TLS & B1 timeout settings."""
    provided_connection = config.attributes.get("connection")
    if provided_connection is not None:
        do_run_migrations(provided_connection)
        return

    db_cfg = _resolve_alembic_database_config()
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(run_async_migrations(db_cfg))
        return

    # If invoked synchronously from inside an existing event loop without a passed connection,
    # execute the async migration runner in an isolated worker thread.
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(asyncio.run, run_async_migrations(db_cfg)).result()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
