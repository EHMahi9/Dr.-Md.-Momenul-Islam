from dataclasses import dataclass
import logging
import os
import re
from typing import AsyncGenerator, Optional
from fastapi import HTTPException
from sqlalchemy import event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

try:
    from app.models.schema import Base
    from app.core.config import (
        DB_COMMAND_TIMEOUT_SEC,
        DB_CONNECT_TIMEOUT_SEC,
        DB_POOL_TIMEOUT_SEC,
        DatabaseConfigSnapshot,
        PG_IDLE_IN_TX_TIMEOUT_MS,
        PG_LOCK_TIMEOUT_MS,
        PG_STATEMENT_TIMEOUT_MS,
        build_asyncpg_ssl_argument,
        compute_database_config_fingerprint,
        is_production_environment,
        resolve_database_config,
    )
except ImportError:
    from backend.app.models.schema import Base
    from backend.app.core.config import (
        DB_COMMAND_TIMEOUT_SEC,
        DB_CONNECT_TIMEOUT_SEC,
        DB_POOL_TIMEOUT_SEC,
        DatabaseConfigSnapshot,
        PG_IDLE_IN_TX_TIMEOUT_MS,
        PG_LOCK_TIMEOUT_MS,
        PG_STATEMENT_TIMEOUT_MS,
        build_asyncpg_ssl_argument,
        compute_database_config_fingerprint,
        is_production_environment,
        resolve_database_config,
    )

logger = logging.getLogger("dr_momenul_islam.db")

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
        # Bounded connection pool & Option B1 timeout policy tailored for Render PostgreSQL (B41-P2-14, #1E-B)
        opts["pool_size"] = int(os.getenv("DB_POOL_SIZE", "5"))
        opts["max_overflow"] = int(os.getenv("DB_MAX_OVERFLOW", "2"))
        opts["pool_timeout"] = DB_POOL_TIMEOUT_SEC
        pg_connect_args = {
            "timeout": DB_CONNECT_TIMEOUT_SEC,
            "command_timeout": DB_COMMAND_TIMEOUT_SEC,
            "server_settings": {
                "statement_timeout": str(PG_STATEMENT_TIMEOUT_MS),
                "lock_timeout": str(PG_LOCK_TIMEOUT_MS),
                "idle_in_transaction_session_timeout": str(PG_IDLE_IN_TX_TIMEOUT_MS),
            },
        }
        ssl_arg = build_asyncpg_ssl_argument(cfg)
        if ssl_arg is not None:
            pg_connect_args["ssl"] = ssl_arg
        opts["connect_args"] = pg_connect_args
    elif ":memory:" in url or cfg.dialect == "sqlite+aiosqlite":
        from sqlalchemy.pool import StaticPool
        if ":memory:" in url:
            opts["poolclass"] = StaticPool
        opts["connect_args"] = {"check_same_thread": False}
    return opts


@dataclass(frozen=True)
class PgTimeoutClassification:
    status_code: int
    error_code: str
    message: str
    sqlstate: Optional[str]
    retry_after: Optional[str] = None
    invalidate_connection: bool = False


def extract_pg_sqlstate(exc: BaseException) -> Optional[str]:
    """Walks wrapped SQLAlchemy/asyncpg exceptions safely to extract a 5-char PostgreSQL SQLSTATE."""
    visited = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in visited:
        visited.add(id(cur))
        for attr in ("sqlstate", "pgcode"):
            val = getattr(cur, attr, None)
            if isinstance(val, str) and len(val) == 5:
                return val
        orig = getattr(cur, "orig", None)
        if isinstance(orig, BaseException) and id(orig) not in visited:
            cur = orig
            continue
        cur = cur.__cause__ if cur.__cause__ is not None else cur.__context__
    return None


def _walk_exception_chain(exc: BaseException):
    visited = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in visited:
        visited.add(id(cur))
        yield cur
        orig = getattr(cur, "orig", None)
        if isinstance(orig, BaseException) and id(orig) not in visited:
            cur = orig
            continue
        cur = cur.__cause__ if cur.__cause__ is not None else cur.__context__


def _is_positively_identified_idle_tx_timeout(
    exc: BaseException,
    sqlstate: Optional[str],
) -> bool:
    """
    Returns True ONLY when the driver positively identified an idle-in-transaction timeout
    (explicit SQLSTATE 25P03, IdleInTransactionSessionTimeoutError, or explicit
    idle-in-transaction termination message). Generic socket closes return False.
    """
    if sqlstate == "25P03":
        return True
    for cur in _walk_exception_chain(exc):
        if type(cur).__name__ == "IdleInTransactionSessionTimeoutError":
            return True
        if "idle-in-transaction timeout" in str(cur).lower():
            return True
    return False


def _is_generic_connection_loss(exc: BaseException) -> bool:
    """
    Detects generic broken/invalidated DB connections without misattributing them to 25P03
    idle-in-transaction timeouts.
    """
    for cur in _walk_exception_chain(exc):
        cls_name = type(cur).__name__
        if cls_name in ("ConnectionDoesNotExistError", "ConnectionResetError"):
            return True
        if getattr(cur, "connection_invalidated", False) is True:
            return True
        msg = str(cur).lower()
        if "underlying connection is closed" in msg or "connection was closed in the middle of operation" in msg:
            return True
    return False


def _is_sqlalchemy_pool_timeout(exc: BaseException) -> bool:
    """
    Positively identifies SQLAlchemy QueuePool acquisition timeouts
    (sqlalchemy.exc.TimeoutError) without misclassifying Python/asyncio TimeoutError
    or generic SQLAlchemy errors as pool exhaustion.
    """
    return any(isinstance(cur, SQLAlchemyTimeoutError) for cur in _walk_exception_chain(exc))


def classify_pg_timeout_exception(exc: BaseException) -> Optional[PgTimeoutClassification]:
    """
    Maps PostgreSQL B1 lock/statement/idle-in-tx timeouts, generic connection loss,
    and SQLAlchemy pool acquisition exhaustion (#1E-E) to sanitized HTTP contracts.
    Never invents a SQLSTATE when the driver did not supply one.
    """
    sqlstate = extract_pg_sqlstate(exc)
    if sqlstate == "55P03":
        return PgTimeoutClassification(
            status_code=409,
            error_code="SESSION_LOCK_CONTENTION",
            message="Session is currently busy processing another request; please retry shortly.",
            sqlstate="55P03",
            retry_after=None,
            invalidate_connection=False,
        )
    if sqlstate == "57014":
        return PgTimeoutClassification(
            status_code=504,
            error_code="DATABASE_QUERY_TIMEOUT",
            message="Database operation exceeded the allowed execution deadline.",
            sqlstate="57014",
            retry_after=None,
            invalidate_connection=False,
        )
    if _is_positively_identified_idle_tx_timeout(exc, sqlstate):
        return PgTimeoutClassification(
            status_code=503,
            error_code="DATABASE_TRANSACTION_TIMEOUT",
            message="Database transaction session expired and was terminated; please retry shortly.",
            sqlstate=sqlstate,
            retry_after="5",
            invalidate_connection=True,
        )
    if _is_generic_connection_loss(exc):
        return PgTimeoutClassification(
            status_code=503,
            error_code="DATABASE_CONNECTION_LOST",
            message="Database connection was lost or reset; please retry shortly.",
            sqlstate=sqlstate,
            retry_after="5",
            invalidate_connection=True,
        )
    if _is_sqlalchemy_pool_timeout(exc):
        return PgTimeoutClassification(
            status_code=503,
            error_code="DATABASE_POOL_EXHAUSTED",
            message="Database connection pool is exhausted; please retry shortly.",
            sqlstate=None,
            retry_after="5",
            invalidate_connection=False,
        )
    return None


async def safe_rollback_and_invalidate(db: AsyncSession, exc: Optional[BaseException] = None) -> None:
    """Safely rolls back an AsyncSession and invalidates dead connections after 25P03/socket termination."""
    try:
        await db.rollback()
    except Exception:
        pass
    if exc is not None:
        classified = classify_pg_timeout_exception(exc)
        if classified is not None and classified.invalidate_connection:
            try:
                await db.invalidate()
            except Exception:
                pass


def build_pg_timeout_http_exception(
    classified: PgTimeoutClassification,
    *,
    route_name: str,
) -> HTTPException:
    """Logs safe diagnostic metadata (no SQL/DSN/user payload) and builds sanitized HTTPException."""
    logger.error(
        "Database timeout/contention on %s (sqlstate=%s code=%s status=%d)",
        route_name,
        classified.sqlstate,
        classified.error_code,
        classified.status_code,
    )
    headers = {"Retry-After": classified.retry_after} if classified.retry_after else None
    return HTTPException(
        status_code=classified.status_code,
        detail={"error": classified.error_code, "message": classified.message},
        headers=headers,
    )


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


def ensure_sqlite_google_identity(sync_conn) -> None:
    columns = inspect(sync_conn).get_columns("accounts")
    if not any(column["name"] == "google_sub" for column in columns):
        sync_conn.execute(text("ALTER TABLE accounts ADD COLUMN google_sub VARCHAR(255)"))
    sync_conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_accounts_google_sub ON accounts (google_sub)"))


async def init_db():
    if is_production_environment() or ENGINE_DB_CONFIG.is_production:
        try:
            from app.core.migrations import verify_production_schema
        except ImportError:
            from backend.app.core.migrations import verify_production_schema

        async with engine.connect() as conn:
            await conn.run_sync(verify_production_schema)
        return

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(ensure_schema_upgrades)
        if conn.dialect.name == "sqlite":
            await conn.run_sync(ensure_sqlite_google_identity)

async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_factory() as session:
        try:
            yield session
        finally:
            await session.close()

# Canonical FastAPI dependency alias
get_db = get_db_session


