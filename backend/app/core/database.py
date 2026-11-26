import os
import re
from typing import AsyncGenerator, Optional
from sqlalchemy import event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

try:
    from app.models.schema import Base
    from app.core.config import (
        DatabaseConfigSnapshot,
        build_asyncpg_ssl_argument,
        compute_database_config_fingerprint,
        is_production_environment,
        resolve_database_config,
    )
except ImportError:
    from backend.app.models.schema import Base
    from backend.app.core.config import (
        DatabaseConfigSnapshot,
        build_asyncpg_ssl_argument,
        compute_database_config_fingerprint,
        is_production_environment,
        resolve_database_config,
    )

ENVIRONMENT = os.getenv("ENVIRONMENT", "development").strip().lower()
RESOLVED_DB_CONFIG: DatabaseConfigSnapshot = resolve_database_config()
DATABASE_URL = RESOLVED_DB_CONFIG.normalized_url


def configure_engine_options(url: str, *, db_config: Optional[DatabaseConfigSnapshot] = None):
    cfg = db_config if db_config is not None else resolve_database_config(database_url=url)
    opts = {
        "echo": False,
        "future": True,
        "pool_pre_ping": True
    }
    if cfg.dialect == "postgresql+asyncpg" or "postgresql" in url or "postgres" in url:
        # Bounded connection pool tailored for Render Free tier limits (B41-P2-14)
        opts["pool_size"] = int(os.getenv("DB_POOL_SIZE", "5"))
        opts["max_overflow"] = int(os.getenv("DB_MAX_OVERFLOW", "2"))
        opts["pool_timeout"] = 30
        ssl_arg = build_asyncpg_ssl_argument(cfg)
        if ssl_arg is not None:
            opts["connect_args"] = {"ssl": ssl_arg}
    elif ":memory:" in url or cfg.dialect == "sqlite+aiosqlite":
        from sqlalchemy.pool import StaticPool
        if ":memory:" in url:
            opts["poolclass"] = StaticPool
        opts["connect_args"] = {"check_same_thread": False}
    return opts


def get_database_tls_mode() -> Optional[str]:
    """Returns safe non-sensitive TLS mode indicator for diagnostics without paths/URLs."""
    return RESOLVED_DB_CONFIG.sslmode


def attach_sqlite_foreign_key_listener(target_engine):
    """Enforces SQLite foreign key cascades and SET NULL (B41-P1-10, B41-P3-13)."""
    @event.listens_for(target_engine.sync_engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        if "sqlite" in target_engine.url.drivername:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

engine = create_async_engine(
    DATABASE_URL,
    **configure_engine_options(DATABASE_URL, db_config=RESOLVED_DB_CONFIG),
)
attach_sqlite_foreign_key_listener(engine)

ENGINE_DB_CONFIG: DatabaseConfigSnapshot = RESOLVED_DB_CONFIG
ENGINE_DB_FINGERPRINT = compute_database_config_fingerprint(ENGINE_DB_CONFIG)


def get_engine_database_config() -> DatabaseConfigSnapshot:
    """Returns the immutable config snapshot recorded at SQLAlchemy engine construction."""
    return ENGINE_DB_CONFIG


def get_engine_database_fingerprint():
    """Returns the immutable non-secret fingerprint captured at engine construction."""
    return ENGINE_DB_FINGERPRINT


def verify_engine_database_config(live_db_config: DatabaseConfigSnapshot) -> None:
    """
    Fails closed if the active SQLAlchemy engine snapshot (including CA trust content SHA-256)
    differs from the validated live startup configuration. Never mutates or reconstructs the engine.
    """
    if compute_database_config_fingerprint(live_db_config) != ENGINE_DB_FINGERPRINT:
        raise RuntimeError(
            "DATABASE_CONFIG_DRIFT: Active database engine configuration does not match validated startup environment or CA trust material."
        )

async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False
)

def _is_positive_idle_ttl_expr(raw_expr: Optional[str]) -> bool:
    """Validates that a SQL CHECK definition strictly enforces idle_ttl_sec > 0."""
    if not isinstance(raw_expr, str) or not raw_expr.strip():
        return False
    norm = raw_expr.strip().lower()
    if norm.startswith("check"):
        norm = norm[5:].strip()
    norm = re.sub(r"\s+", " ", norm.replace('"', "")).strip()
    while norm.startswith("(") and norm.endswith(")"):
        depth = 0
        balanced = True
        for idx, ch in enumerate(norm):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(norm) - 1:
                    balanced = False
                    break
        if balanced and depth == 0:
            norm = norm[1:-1].strip()
        else:
            break
    norm = re.sub(r"\(\s*idle_ttl_sec\s*\)", "idle_ttl_sec", norm)
    return norm in {
        "idle_ttl_sec > 0",
        "idle_ttl_sec >= 1",
        "0 < idle_ttl_sec",
        "1 <= idle_ttl_sec",
        "idle_ttl_sec::integer > 0",
        "idle_ttl_sec::integer >= 1",
    }


def _has_positive_idle_ttl_check(inspector) -> bool:
    """Returns True only if candidate_sessions enforces idle_ttl_sec > 0 by expression."""
    found_positive = False
    for chk in inspector.get_check_constraints("candidate_sessions"):
        name = (chk.get("name") or "").strip().lower()
        sql_txt = chk.get("sqltext")
        is_valid_expr = _is_positive_idle_ttl_expr(sql_txt)
        if name == "chk_candidate_session_idle_ttl_positive" and not is_valid_expr:
            return False
        if is_valid_expr:
            found_positive = True
    return found_positive


def ensure_schema_upgrades(sync_conn) -> None:
    """
    Idempotent schema migration & invariant verification for candidate_sessions.idle_ttl_sec.
    - PostgreSQL: adds column if absent, backfills NULL -> 900, fails on non-positive rows,
      unconditionally enforces SET DEFAULT 900 and SET NOT NULL regardless of prior nullability,
      and inspects pg_get_constraintdef(c.oid) scoped to table+schema so same-name invalid CHECK
      constraints fail closed with SCHEMA_MIGRATION_ERROR instead of being accepted by name.
    - SQLite: adds column with NOT NULL + CHECK (idle_ttl_sec > 0) when absent; when
      idle_ttl_sec pre-exists, verifies both NOT NULL and actual CHECK expression semantics and
      fails closed with RuntimeError('SCHEMA_MIGRATION_ERROR: ...') if incomplete or invalid.
    """
    inspector = inspect(sync_conn)
    if not inspector.has_table("candidate_sessions"):
        return
    cols_by_name = {col["name"]: col for col in inspector.get_columns("candidate_sessions")}
    dialect_name = sync_conn.dialect.name

    if dialect_name == "postgresql":
        if "idle_ttl_sec" not in cols_by_name:
            sync_conn.execute(text(
                "ALTER TABLE candidate_sessions ADD COLUMN IF NOT EXISTS idle_ttl_sec INTEGER NOT NULL DEFAULT 900"
            ))
        sync_conn.execute(text(
            "UPDATE candidate_sessions SET idle_ttl_sec = 900 WHERE idle_ttl_sec IS NULL"
        ))
        bad_count = sync_conn.execute(text(
            "SELECT COUNT(*) FROM candidate_sessions WHERE idle_ttl_sec <= 0"
        )).scalar()
        if bad_count and int(bad_count) > 0:
            raise RuntimeError(
                f"SCHEMA_MIGRATION_ERROR: candidate_sessions contains {bad_count} row(s) with non-positive idle_ttl_sec"
            )
        # Enforce server default and NOT NULL unconditionally regardless of pre-existing column state
        sync_conn.execute(text(
            "ALTER TABLE candidate_sessions ALTER COLUMN idle_ttl_sec SET DEFAULT 900"
        ))
        sync_conn.execute(text(
            "ALTER TABLE candidate_sessions ALTER COLUMN idle_ttl_sec SET NOT NULL"
        ))
        existing_def = sync_conn.execute(text(
            "SELECT pg_get_constraintdef(c.oid) "
            "FROM pg_constraint c "
            "JOIN pg_class t ON t.oid = c.conrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "WHERE t.relname = 'candidate_sessions' "
            "AND n.nspname = current_schema() "
            "AND c.contype = 'c' "
            "AND c.conname = 'chk_candidate_session_idle_ttl_positive'"
        )).scalar()
        if existing_def is None:
            sync_conn.execute(text(
                "ALTER TABLE candidate_sessions ADD CONSTRAINT chk_candidate_session_idle_ttl_positive CHECK (idle_ttl_sec > 0)"
            ))
        elif not _is_positive_idle_ttl_expr(existing_def):
            raise RuntimeError(
                f"SCHEMA_MIGRATION_ERROR: existing constraint chk_candidate_session_idle_ttl_positive "
                f"has invalid definition {existing_def!r}"
            )
        return

    # SQLite path
    if "idle_ttl_sec" not in cols_by_name:
        sync_conn.execute(text(
            "ALTER TABLE candidate_sessions ADD COLUMN idle_ttl_sec INTEGER NOT NULL DEFAULT 900 CHECK (idle_ttl_sec > 0)"
        ))
        sync_conn.execute(text(
            "UPDATE candidate_sessions SET idle_ttl_sec = 900 WHERE idle_ttl_sec IS NULL"
        ))
        inspector = inspect(sync_conn)
        cols_by_name = {col["name"]: col for col in inspector.get_columns("candidate_sessions")}

    idle_col = cols_by_name.get("idle_ttl_sec")
    has_check = _has_positive_idle_ttl_check(inspector)
    if idle_col is None or idle_col.get("nullable", True) or not has_check:
        raise RuntimeError(
            "SCHEMA_MIGRATION_ERROR: existing SQLite table candidate_sessions.idle_ttl_sec has incomplete constraints "
            f"(nullable={idle_col.get('nullable') if idle_col else 'missing'}, has_positive_check={has_check}); "
            "table rebuild or fresh migration required"
        )
    sync_conn.execute(text(
        "UPDATE candidate_sessions SET idle_ttl_sec = 900 WHERE idle_ttl_sec IS NULL"
    ))


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(ensure_schema_upgrades)

async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_factory() as session:
        try:
            yield session
        finally:
            await session.close()

# Canonical FastAPI dependency alias
get_db = get_db_session


