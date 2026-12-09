from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Optional, Sequence

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, pool, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.sql import sqltypes

try:
    from app.core.config import (
        DatabaseConfigSnapshot,
        resolve_database_config,
    )
    from app.core.database import (
        attach_sqlite_foreign_key_listener,
        configure_engine_options,
        _is_positive_idle_ttl_expr,
    )
except ImportError:
    from backend.app.core.config import (
        DatabaseConfigSnapshot,
        resolve_database_config,
    )
    from backend.app.core.database import (
        attach_sqlite_foreign_key_listener,
        configure_engine_options,
        _is_positive_idle_ttl_expr,
    )


BASELINE_REVISION = "0003_accounts_rbac_study"
RETENTION_REVISION = "0002_retention_purge"
LEGACY_0001_REVISION = "0001_initial_viva_schema"
_RETENTION_0002_INDEX_NAMES = frozenset(
    {
        "ix_candidate_sessions_created_at",
        "ix_candidate_sessions_expires_at",
        "ix_idempotency_records_lease_expires_at",
    }
)
_BACKEND_DIR = Path(__file__).resolve().parents[2]
_ALEMBIC_INI_PATH = _BACKEND_DIR / "alembic.ini"
_ALEMBIC_SCRIPT_DIR = _BACKEND_DIR / "alembic"


@dataclass(frozen=True)
class ExpectedColumnSpec:
    name: str
    kind: str  # "string", "integer", "float", "boolean", "text", "json", "datetime_tz"
    nullable: bool
    length: Optional[int] = None
    default_pattern: Optional[str] = None


@dataclass(frozen=True)
class ExpectedFKSpec:
    constrained_columns: tuple[str, ...]
    referred_table: str
    referred_columns: tuple[str, ...]
    ondelete: Optional[str]
    pg_name: str


@dataclass(frozen=True)
class ExpectedUniqueSpec:
    name: str
    column_names: tuple[str, ...]


@dataclass(frozen=True)
class ExpectedIndexSpec:
    name: str
    column_names: tuple[str, ...]
    unique: bool


@dataclass(frozen=True)
class ExpectedCheckSpec:
    name: str
    validator_key: str  # "idle_ttl_positive" | "evaluation_score_bounds"


@dataclass(frozen=True)
class ExpectedTableSpec:
    name: str
    pk_columns: tuple[str, ...]
    pg_pk_name: str
    columns: tuple[ExpectedColumnSpec, ...]
    fks: tuple[ExpectedFKSpec, ...] = ()
    uniques: tuple[ExpectedUniqueSpec, ...] = ()
    checks: tuple[ExpectedCheckSpec, ...] = ()
    indexes: tuple[ExpectedIndexSpec, ...] = ()


_RETENTION_SCHEMA_TABLES: tuple[ExpectedTableSpec, ...] = (
    ExpectedTableSpec(
        name="candidates",
        pk_columns=("id",),
        pg_pk_name="candidates_pkey",
        columns=(
            ExpectedColumnSpec("id", "string", nullable=False, length=36),
            ExpectedColumnSpec("external_id", "string", nullable=False, length=64),
            ExpectedColumnSpec("status", "string", nullable=False, length=32),
            ExpectedColumnSpec("created_at", "datetime_tz", nullable=False),
        ),
        indexes=(
            ExpectedIndexSpec("ix_candidates_external_id", ("external_id",), unique=True),
        ),
    ),
    ExpectedTableSpec(
        name="candidate_sessions",
        pk_columns=("id",),
        pg_pk_name="candidate_sessions_pkey",
        columns=(
            ExpectedColumnSpec("id", "string", nullable=False, length=36),
            ExpectedColumnSpec("candidate_id", "string", nullable=False, length=36),
            ExpectedColumnSpec("session_state", "string", nullable=False, length=32),
            ExpectedColumnSpec("turn_counter", "integer", nullable=False),
            ExpectedColumnSpec("process_generation_id", "string", nullable=False, length=36),
            ExpectedColumnSpec("version", "integer", nullable=False),
            ExpectedColumnSpec("idle_ttl_sec", "integer", nullable=False, default_pattern=r"(?<!\d)900(?!\d)"),
            ExpectedColumnSpec("created_at", "datetime_tz", nullable=False),
            ExpectedColumnSpec("expires_at", "datetime_tz", nullable=False),
            ExpectedColumnSpec("last_activity_at", "datetime_tz", nullable=False),
        ),
        fks=(
            ExpectedFKSpec(
                constrained_columns=("candidate_id",),
                referred_table="candidates",
                referred_columns=("id",),
                ondelete="CASCADE",
                pg_name="candidate_sessions_candidate_id_fkey",
            ),
        ),
        checks=(
            ExpectedCheckSpec(
                name="chk_candidate_session_idle_ttl_positive",
                validator_key="idle_ttl_positive",
            ),
        ),
        indexes=(
            ExpectedIndexSpec("ix_candidate_sessions_candidate_id", ("candidate_id",), unique=False),
            ExpectedIndexSpec("ix_candidate_sessions_created_at", ("created_at",), unique=False),
            ExpectedIndexSpec("ix_candidate_sessions_expires_at", ("expires_at",), unique=False),
        ),
    ),
    ExpectedTableSpec(
        name="candidate_turns",
        pk_columns=("id",),
        pg_pk_name="candidate_turns_pkey",
        columns=(
            ExpectedColumnSpec("id", "string", nullable=False, length=36),
            ExpectedColumnSpec("session_id", "string", nullable=False, length=36),
            ExpectedColumnSpec("turn_index", "integer", nullable=False),
            ExpectedColumnSpec("turn_state", "string", nullable=False, length=32),
            ExpectedColumnSpec("retrieval_state", "string", nullable=False, length=32),
            ExpectedColumnSpec("eval_state", "string", nullable=False, length=32),
            ExpectedColumnSpec("user_input", "text", nullable=False),
            ExpectedColumnSpec("safe_response", "text", nullable=True),
            ExpectedColumnSpec("version", "integer", nullable=False),
            ExpectedColumnSpec("created_at", "datetime_tz", nullable=False),
        ),
        fks=(
            ExpectedFKSpec(
                constrained_columns=("session_id",),
                referred_table="candidate_sessions",
                referred_columns=("id",),
                ondelete="CASCADE",
                pg_name="candidate_turns_session_id_fkey",
            ),
        ),
        uniques=(
            ExpectedUniqueSpec("uq_session_turn_index", ("session_id", "turn_index")),
        ),
        indexes=(
            ExpectedIndexSpec("ix_candidate_turns_session_id", ("session_id",), unique=False),
        ),
    ),
    ExpectedTableSpec(
        name="evaluations",
        pk_columns=("id",),
        pg_pk_name="evaluations_pkey",
        columns=(
            ExpectedColumnSpec("id", "string", nullable=False, length=36),
            ExpectedColumnSpec("turn_id", "string", nullable=False, length=36),
            ExpectedColumnSpec("score", "float", nullable=False),
            ExpectedColumnSpec("rubric_version", "string", nullable=False, length=32),
            ExpectedColumnSpec("rubric_scores", "json", nullable=False),
            ExpectedColumnSpec("unsafe_drain_flag", "boolean", nullable=False),
            ExpectedColumnSpec("eval_outcome", "string", nullable=False, length=32),
            ExpectedColumnSpec("created_at", "datetime_tz", nullable=False),
        ),
        fks=(
            ExpectedFKSpec(
                constrained_columns=("turn_id",),
                referred_table="candidate_turns",
                referred_columns=("id",),
                ondelete="CASCADE",
                pg_name="evaluations_turn_id_fkey",
            ),
        ),
        uniques=(
            ExpectedUniqueSpec("evaluations_turn_id_key", ("turn_id",)),
        ),
        checks=(
            ExpectedCheckSpec(
                name="chk_evaluation_score_bounds",
                validator_key="evaluation_score_bounds",
            ),
        ),
    ),
    ExpectedTableSpec(
        name="emergency_audits",
        pk_columns=("id",),
        pg_pk_name="emergency_audits_pkey",
        columns=(
            ExpectedColumnSpec("id", "string", nullable=False, length=36),
            ExpectedColumnSpec("session_id", "string", nullable=True, length=36),
            ExpectedColumnSpec("query_intent_category", "string", nullable=False, length=64),
            ExpectedColumnSpec("input_length_chars", "integer", nullable=False),
            ExpectedColumnSpec("reason_code", "string", nullable=False, length=64),
            ExpectedColumnSpec("timestamp", "datetime_tz", nullable=False),
        ),
        fks=(
            ExpectedFKSpec(
                constrained_columns=("session_id",),
                referred_table="candidate_sessions",
                referred_columns=("id",),
                ondelete="SET NULL",
                pg_name="emergency_audits_session_id_fkey",
            ),
        ),
    ),
    ExpectedTableSpec(
        name="idempotency_records",
        pk_columns=("id",),
        pg_pk_name="idempotency_records_pkey",
        columns=(
            ExpectedColumnSpec("id", "string", nullable=False, length=36),
            ExpectedColumnSpec("candidate_id", "string", nullable=False, length=36),
            ExpectedColumnSpec("endpoint", "string", nullable=False, length=64),
            ExpectedColumnSpec("operation", "string", nullable=False, length=64),
            ExpectedColumnSpec("idempotency_key", "string", nullable=False, length=128),
            ExpectedColumnSpec("canonical_request_hash", "string", nullable=False, length=64),
            ExpectedColumnSpec("status", "string", nullable=False, length=32),
            ExpectedColumnSpec("owner_lease_token", "string", nullable=False, length=36),
            ExpectedColumnSpec("epoch", "integer", nullable=False),
            ExpectedColumnSpec("lease_expires_at", "datetime_tz", nullable=False),
            ExpectedColumnSpec("response_payload", "json", nullable=True),
            ExpectedColumnSpec("created_at", "datetime_tz", nullable=False),
            ExpectedColumnSpec("updated_at", "datetime_tz", nullable=False),
        ),
        uniques=(
            ExpectedUniqueSpec(
                "uq_idempotency_scope",
                ("candidate_id", "endpoint", "operation", "idempotency_key"),
            ),
        ),
        indexes=(
            ExpectedIndexSpec(
                "ix_idempotency_lookup",
                ("candidate_id", "endpoint", "operation", "idempotency_key"),
                unique=False,
            ),
            ExpectedIndexSpec(
                "ix_idempotency_records_lease_expires_at",
                ("lease_expires_at",),
                unique=False,
            ),
        ),
    ),
    ExpectedTableSpec(
        name="nonce_ledger",
        pk_columns=("id",),
        pg_pk_name="nonce_ledger_pkey",
        columns=(
            ExpectedColumnSpec("id", "string", nullable=False, length=36),
            ExpectedColumnSpec("candidate_id", "string", nullable=False, length=36),
            ExpectedColumnSpec("nonce_hex", "string", nullable=False, length=64),
            ExpectedColumnSpec("expires_at", "datetime_tz", nullable=False),
            ExpectedColumnSpec("created_at", "datetime_tz", nullable=False),
        ),
        uniques=(
            ExpectedUniqueSpec("uq_candidate_nonce", ("candidate_id", "nonce_hex")),
        ),
        indexes=(
            ExpectedIndexSpec("ix_nonce_ledger_candidate_id", ("candidate_id",), unique=False),
            ExpectedIndexSpec("ix_nonce_ledger_nonce_hex", ("nonce_hex",), unique=False),
            ExpectedIndexSpec("ix_nonce_ledger_expires_at", ("expires_at",), unique=False),
        ),
    ),
)

_CANDIDATES_0002 = _RETENTION_SCHEMA_TABLES[0]
EXPECTED_SCHEMA_TABLES: tuple[ExpectedTableSpec, ...] = (
    replace(
        _CANDIDATES_0002,
        columns=(*_CANDIDATES_0002.columns, ExpectedColumnSpec("account_id", "string", True, length=36)),
        fks=(ExpectedFKSpec(("account_id",), "accounts", ("id",), "SET NULL", "candidates_account_id_fkey"),),
        indexes=(*_CANDIDATES_0002.indexes, ExpectedIndexSpec("ix_candidates_account_id", ("account_id",), False)),
    ),
    *_RETENTION_SCHEMA_TABLES[1:],
    ExpectedTableSpec(
        "accounts", ('id',), "accounts_pkey",
        columns=(
            ExpectedColumnSpec("id", "string", False, length=36),
            ExpectedColumnSpec("email", "string", False, length=255),
            ExpectedColumnSpec("password_hash", "string", False, length=255),
            ExpectedColumnSpec("role", "string", False, length=32, default_pattern="^learner$|^'learner'(?:::character varying)?$"),
            ExpectedColumnSpec("status", "string", False, length=32, default_pattern="^ACTIVE$|^'ACTIVE'(?:::character varying)?$"),
            ExpectedColumnSpec("token_version", "integer", False, default_pattern="^1$|^'1'(?:::character varying)?$"),
            ExpectedColumnSpec("created_at", "datetime_tz", False),
        ),
        uniques=(
            ExpectedUniqueSpec("uq_accounts_email", ('email',)),
        ),
    ),
    ExpectedTableSpec(
        "study_entitlements", ('id',), "study_entitlements_pkey",
        columns=(
            ExpectedColumnSpec("id", "string", False, length=36),
            ExpectedColumnSpec("account_id", "string", False, length=36),
            ExpectedColumnSpec("plan_code", "string", False, length=32, default_pattern="^FREE_TRIAL$|^'FREE_TRIAL'(?:::character varying)?$"),
            ExpectedColumnSpec("status", "string", False, length=32, default_pattern="^ACTIVE$|^'ACTIVE'(?:::character varying)?$"),
            ExpectedColumnSpec("free_turns_limit", "integer", False, default_pattern="^5$|^'5'(?:::character varying)?$"),
            ExpectedColumnSpec("free_turns_used", "integer", False, default_pattern="^0$|^'0'(?:::character varying)?$"),
            ExpectedColumnSpec("expires_at", "datetime_tz", True),
            ExpectedColumnSpec("version", "integer", False, default_pattern="^1$|^'1'(?:::character varying)?$"),
            ExpectedColumnSpec("updated_at", "datetime_tz", False),
        ),
        fks=(ExpectedFKSpec(("account_id",), "accounts", ("id",), "CASCADE", "study_entitlements_account_id_fkey"),),
        uniques=(
            ExpectedUniqueSpec("uq_study_entitlements_account_id", ('account_id',)),
        ),
        checks=(
            ExpectedCheckSpec("chk_study_entitlements_limit_nonneg", "free_turns_limit"),
            ExpectedCheckSpec("chk_study_entitlements_used_nonneg", "free_turns_used"),
        ),
    ),
    ExpectedTableSpec(
        "study_usage_ledger", ('id',), "study_usage_ledger_pkey",
        columns=(
            ExpectedColumnSpec("id", "string", False, length=36),
            ExpectedColumnSpec("account_id", "string", False, length=36),
            ExpectedColumnSpec("idempotency_key", "string", False, length=128),
            ExpectedColumnSpec("outcome_type", "string", False, length=32),
            ExpectedColumnSpec("credits_delta", "integer", False),
            ExpectedColumnSpec("request_digest", "string", False, length=64),
            ExpectedColumnSpec("created_at", "datetime_tz", False),
        ),
        fks=(ExpectedFKSpec(("account_id",), "accounts", ("id",), "CASCADE", "study_usage_ledger_account_id_fkey"),),
        uniques=(
            ExpectedUniqueSpec("uq_study_usage_account_idem", ('account_id', 'idempotency_key')),
        ),
    ),
    ExpectedTableSpec(
        "admin_audit_logs", ('id',), "admin_audit_logs_pkey",
        columns=(
            ExpectedColumnSpec("id", "string", False, length=36),
            ExpectedColumnSpec("actor_account_id", "string", True, length=36),
            ExpectedColumnSpec("actor_role", "string", False, length=32),
            ExpectedColumnSpec("action", "string", False, length=64),
            ExpectedColumnSpec("target_account_id", "string", True, length=36),
            ExpectedColumnSpec("details_json", "json", False),
            ExpectedColumnSpec("created_at", "datetime_tz", False),
        ),
        fks=(ExpectedFKSpec(("actor_account_id",), "accounts", ("id",), "SET NULL", "admin_audit_logs_actor_account_id_fkey"),),
    ),
    ExpectedTableSpec(
        "revoked_tokens", ('jti',), "revoked_tokens_pkey",
        columns=(
            ExpectedColumnSpec("jti", "string", False, length=64),
            ExpectedColumnSpec("account_id", "string", False, length=36),
            ExpectedColumnSpec("expires_at", "datetime_tz", False),
            ExpectedColumnSpec("created_at", "datetime_tz", False),
        ),
        fks=(ExpectedFKSpec(("account_id",), "accounts", ("id",), "CASCADE", "revoked_tokens_account_id_fkey"),),
    ),
)


def _strip_outer_parens(expr: str) -> str:
    s = expr.strip()
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        balanced = True
        for idx, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(s) - 1:
                    balanced = False
                    break
        if balanced and depth == 0:
            s = s[1:-1].strip()
        else:
            break
    return s


def validate_evaluation_score_bounds_expr(raw_expr: Optional[str]) -> bool:
    """Validates semantically that a CHECK constraint enforces 0.0 <= score <= 1.0."""
    if not isinstance(raw_expr, str) or not raw_expr.strip():
        return False
    norm = raw_expr.strip().lower()
    if norm.startswith("check"):
        norm = norm[5:].strip()
    norm = norm.replace('"', "")
    norm = re.sub(r"::\s*(double precision|float8?|real|numeric)", "", norm)
    norm = re.sub(r"\s+", " ", norm).strip()
    norm = _strip_outer_parens(norm)
    parts = [ _strip_outer_parens(p) for p in re.split(r"\s+and\s+", norm) ]
    if len(parts) != 2:
        return False

    cleaned = set()
    for part in parts:
        p = re.sub(r"\(\s*score\s*\)", "score", part)
        p = re.sub(r"\(\s*([01](?:\.0+)?)\s*\)", r"\1", p)
        p = re.sub(r"\s+", " ", p).strip()
        cleaned.add(p)

    lower_ok = any(p in cleaned for p in ("score >= 0", "score >= 0.0", "0 <= score", "0.0 <= score"))
    upper_ok = any(p in cleaned for p in ("score <= 1", "score <= 1.0", "1 >= score", "1.0 >= score"))
    return lower_ok and upper_ok


def _column_type_matches(actual_type: Any, spec: ExpectedColumnSpec, dialect_name: str) -> Optional[str]:
    if spec.kind == "string":
        if not isinstance(actual_type, sqltypes.String) or isinstance(actual_type, sqltypes.Text):
            return f"expected String({spec.length}), got {actual_type!r}"
        if spec.length is not None and getattr(actual_type, "length", None) != spec.length:
            return f"expected String({spec.length}), got String({getattr(actual_type, 'length', None)})"
        return None
    if spec.kind == "text":
        if not isinstance(actual_type, sqltypes.Text):
            return f"expected Text, got {actual_type!r}"
        return None
    if spec.kind == "integer":
        if not isinstance(actual_type, sqltypes.Integer):
            return f"expected Integer, got {actual_type!r}"
        return None
    if spec.kind == "float":
        if not isinstance(actual_type, sqltypes.Float):
            return f"expected Float, got {actual_type!r}"
        return None
    if spec.kind == "boolean":
        if not isinstance(actual_type, sqltypes.Boolean):
            return f"expected Boolean, got {actual_type!r}"
        return None
    if spec.kind == "json":
        if not (isinstance(actual_type, sqltypes.JSON) or "json" in str(actual_type).lower()):
            return f"expected JSON, got {actual_type!r}"
        return None
    if spec.kind == "datetime_tz":
        if not isinstance(actual_type, sqltypes.DateTime):
            return f"expected DateTime(timezone=True), got {actual_type!r}"
        if dialect_name == "postgresql" and not bool(getattr(actual_type, "timezone", False)):
            return f"expected TIMESTAMP WITH TIME ZONE (timezone=True), got {actual_type!r}"
        return None
    return f"unknown expected kind {spec.kind!r}"


def get_alembic_config(
    *,
    alembic_ini_path: Optional[Path] = None,
    script_location: Optional[Path] = None,
    database_url: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> Config:
    ini_path = Path(alembic_ini_path or _ALEMBIC_INI_PATH)
    if not ini_path.is_file():
        raise RuntimeError(f"SCHEMA_MIGRATION_ERROR: Alembic configuration file missing at {ini_path}")
    cfg = Config(str(ini_path))
    cfg.set_main_option("script_location", str(script_location or _ALEMBIC_SCRIPT_DIR))
    if database_url:
        cfg.set_main_option("sqlalchemy.url", database_url)
    if environ is not None:
        cfg.attributes["environ"] = dict(environ)
    cfg.attributes["skip_logging_config"] = True
    return cfg


def get_expected_alembic_head(config: Optional[Config] = None) -> str:
    cfg = config or get_alembic_config()
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    if len(heads) != 1:
        raise RuntimeError(
            f"SCHEMA_MIGRATION_ERROR: expected single Alembic head revision, found {len(heads)}: {heads}"
        )
    return heads[0]


def _check_validator(validator_key: str, sqltext: Optional[str]) -> bool:
    if validator_key == "idle_ttl_positive":
        return _is_positive_idle_ttl_expr(sqltext)
    if validator_key == "evaluation_score_bounds":
        return validate_evaluation_score_bounds_expr(sqltext)
    if validator_key in {"free_turns_limit", "free_turns_used"}:
        normalized = re.sub(r"[\s()]", "", sqltext or "").lower()
        return normalized == f"{validator_key}>=0"
    return False


GOOGLE_REVISION = "0004_google_oauth"
_GOOGLE_HANDOFF_TABLE = ExpectedTableSpec(
    name="google_oauth_handoffs",
    pk_columns=("code_hash",),
    pg_pk_name="google_oauth_handoffs_pkey",
    columns=(
        ExpectedColumnSpec("code_hash", "string", nullable=False, length=64),
        ExpectedColumnSpec("account_id", "string", nullable=False, length=36),
        ExpectedColumnSpec("expires_at", "datetime_tz", nullable=False),
        ExpectedColumnSpec("created_at", "datetime_tz", nullable=False),
    ),
    fks=(ExpectedFKSpec(
        ("account_id",), "accounts", ("id",), "CASCADE", "google_oauth_handoffs_account_id_fkey",
    ),),
    indexes=(ExpectedIndexSpec("ix_google_oauth_handoffs_expires_at", ("expires_at",), False),),
)


def _schema_tables_for_revision(target_revision: Optional[str]) -> tuple[ExpectedTableSpec, ...]:
    if target_revision is None or target_revision == GOOGLE_REVISION:
        return tuple(
            replace(
                table,
                columns=table.columns + (ExpectedColumnSpec("google_sub", "string", True, 255),),
                indexes=table.indexes + (ExpectedIndexSpec("ix_accounts_google_sub", ("google_sub",), True),),
            ) if table.name == "accounts" else table
            for table in EXPECTED_SCHEMA_TABLES
        ) + (_GOOGLE_HANDOFF_TABLE,)
    if target_revision == BASELINE_REVISION:
        return EXPECTED_SCHEMA_TABLES
    if target_revision == RETENTION_REVISION:
        return _RETENTION_SCHEMA_TABLES
    if target_revision == LEGACY_0001_REVISION:
        return tuple(
            ExpectedTableSpec(
                name=t.name,
                pk_columns=t.pk_columns,
                pg_pk_name=t.pg_pk_name,
                columns=t.columns,
                fks=t.fks,
                uniques=t.uniques,
                checks=t.checks,
                indexes=tuple(
                    idx for idx in t.indexes if idx.name not in _RETENTION_0002_INDEX_NAMES
                ),
            )
            for t in _RETENTION_SCHEMA_TABLES
        )
    raise ValueError(f"Unsupported target schema revision for verification: {target_revision!r}")


def collect_schema_invariant_errors(
    sync_conn,
    *,
    expected_tables: Optional[Sequence[ExpectedTableSpec]] = None,
) -> list[str]:
    """
    Pure read-only exact structural & semantic schema verifier across all 7 ORM tables.
    Enforces exact parity (zero missing AND zero unexpected objects) across:
      - Managed tables in current_schema() (only the revision’s ORM tables and alembic_version permitted),
      - Column names, types, nullability, and server defaults (no unexpected defaults),
      - Primary keys, Foreign keys (+ ON DELETE), Unique constraints, Validated CHECK constraints,
      - Explicit indexes (excluding PostgreSQL constraint-backing indexes reported via duplicates_constraint),
        rejecting invalid, unready, partial, expression, or non-btree index substitutes.
    Returns an empty list when all invariants hold, otherwise concrete mismatch reasons.
    Never performs DDL or mutating queries.
    """
    table_specs = tuple(expected_tables) if expected_tables is not None else _schema_tables_for_revision(GOOGLE_REVISION)
    inspector = inspect(sync_conn)
    dialect_name = sync_conn.dialect.name
    errors: list[str] = []
    existing_tables = set(inspector.get_table_names())
    expected_table_names = {spec.name for spec in table_specs}
    unexpected_tables = sorted(existing_tables - expected_table_names - {"alembic_version"})
    if unexpected_tables:
        errors.append(f"unexpected table(s) present: {unexpected_tables}")

    pg_unvalidated_checks: set[tuple[str, str]] = set()
    pg_index_meta: dict[tuple[str, str], dict[str, Any]] = {}
    sqlite_partial_indexes: set[tuple[str, str]] = set()
    if dialect_name == "postgresql":
        rows = sync_conn.execute(
            text(
                "SELECT t.relname, c.conname, c.convalidated "
                "FROM pg_constraint c "
                "JOIN pg_class t ON t.oid = c.conrelid "
                "JOIN pg_namespace n ON n.oid = t.relnamespace "
                "WHERE n.nspname = current_schema() AND c.contype = 'c'"
            )
        ).fetchall()
        for relname, conname, convalidated in rows:
            if not convalidated:
                pg_unvalidated_checks.add((str(relname), str(conname)))

        idx_rows = sync_conn.execute(
            text(
                "SELECT t.relname, ic.relname, ix.indisvalid, ix.indisready, ix.indislive, "
                "(ix.indpred IS NOT NULL) AS is_partial, "
                "(ix.indexprs IS NOT NULL) AS is_expression, "
                "am.amname "
                "FROM pg_index ix "
                "JOIN pg_class ic ON ic.oid = ix.indexrelid "
                "JOIN pg_class t ON t.oid = ix.indrelid "
                "JOIN pg_namespace n ON n.oid = t.relnamespace "
                "JOIN pg_am am ON am.oid = ic.relam "
                "WHERE n.nspname = current_schema()"
            )
        ).fetchall()
        for relname, idx_name, is_valid, is_ready, is_live, is_partial, is_expr, amname in idx_rows:
            pg_index_meta[(str(relname), str(idx_name))] = {
                "valid": bool(is_valid),
                "ready": bool(is_ready),
                "live": bool(is_live),
                "partial": bool(is_partial),
                "expression": bool(is_expr),
                "amname": str(amname),
            }
    elif dialect_name == "sqlite":
        sq_rows = sync_conn.execute(
            text(
                "SELECT tbl_name, name, sql FROM sqlite_master "
                "WHERE type = 'index' AND sql IS NOT NULL"
            )
        ).fetchall()
        for tbl_name, idx_name, idx_sql in sq_rows:
            if re.search(r"\bWHERE\b", str(idx_sql), flags=re.IGNORECASE):
                sqlite_partial_indexes.add((str(tbl_name), str(idx_name)))

    for table_spec in table_specs:
        tname = table_spec.name
        if tname not in existing_tables:
            errors.append(f"missing table {tname!r}")
            continue

        actual_cols = {col["name"]: col for col in inspector.get_columns(tname)}
        expected_col_names = {col_spec.name for col_spec in table_spec.columns}
        extra_cols = sorted(set(actual_cols) - expected_col_names)
        if extra_cols:
            errors.append(f"{tname}: unexpected extra column(s) {extra_cols}")

        for col_spec in table_spec.columns:
            actual_col = actual_cols.get(col_spec.name)
            if actual_col is None:
                errors.append(f"{tname}.{col_spec.name}: missing column")
                continue
            actual_nullable = bool(actual_col.get("nullable", True))
            if actual_nullable != col_spec.nullable:
                errors.append(
                    f"{tname}.{col_spec.name}: expected nullable={col_spec.nullable}, got {actual_nullable}"
                )
            type_err = _column_type_matches(actual_col.get("type"), col_spec, dialect_name)
            if type_err is not None:
                errors.append(f"{tname}.{col_spec.name}: {type_err}")
            raw_default = actual_col.get("default")
            if col_spec.default_pattern is not None:
                if raw_default is None or not re.search(col_spec.default_pattern, str(raw_default)):
                    errors.append(
                        f"{tname}.{col_spec.name}: missing or mismatched server default {col_spec.default_pattern!r} (got {raw_default!r})"
                    )
            elif raw_default is not None:
                errors.append(
                    f"{tname}.{col_spec.name}: unexpected server default {raw_default!r}"
                )

        pk = inspector.get_pk_constraint(tname) or {}
        pk_cols = tuple(pk.get("constrained_columns") or ())
        if pk_cols != table_spec.pk_columns:
            errors.append(f"{tname}: expected PK {table_spec.pk_columns}, got {pk_cols}")
        elif dialect_name == "postgresql" and pk.get("name") != table_spec.pg_pk_name:
            errors.append(f"{tname}: expected PK name {table_spec.pg_pk_name!r}, got {pk.get('name')!r}")

        actual_fks = inspector.get_foreign_keys(tname)
        sqlite_delete_actions = {}
        if dialect_name == "sqlite":
            # SQLite reflection omits ON DELETE for inline REFERENCES added by ALTER TABLE.
            quoted_table = sync_conn.dialect.identifier_preparer.quote(tname)
            sqlite_delete_actions = {
                (row["from"], row["table"], row["to"]): row["on_delete"]
                for row in sync_conn.exec_driver_sql(f"PRAGMA foreign_key_list({quoted_table})").mappings()
            }
        expected_fk_sigs = {
            (fk.constrained_columns, fk.referred_table, fk.referred_columns)
            for fk in table_spec.fks
        }
        for fk in actual_fks:
            fk_sig = (
                tuple(fk.get("constrained_columns") or ()),
                fk.get("referred_table"),
                tuple(fk.get("referred_columns") or ()),
            )
            if fk_sig not in expected_fk_sigs:
                errors.append(
                    f"{tname}: unexpected FK constraint {fk.get('name')!r} {fk_sig}"
                )
        for fk_spec in table_spec.fks:
            matched_fk = None
            for fk in actual_fks:
                if (
                    tuple(fk.get("constrained_columns") or ()) == fk_spec.constrained_columns
                    and fk.get("referred_table") == fk_spec.referred_table
                    and tuple(fk.get("referred_columns") or ()) == fk_spec.referred_columns
                ):
                    matched_fk = fk
                    break
            if matched_fk is None:
                errors.append(
                    f"{tname}: missing FK {fk_spec.constrained_columns} -> {fk_spec.referred_table}{fk_spec.referred_columns}"
                )
                continue
            actual_ondelete = ((matched_fk.get("options") or {}).get("ondelete") or "").upper() or None
            if dialect_name == "sqlite" and len(fk_spec.constrained_columns) == 1:
                action = sqlite_delete_actions.get(
                    (fk_spec.constrained_columns[0], fk_spec.referred_table, fk_spec.referred_columns[0])
                )
                actual_ondelete = None if action == "NO ACTION" else action
            if actual_ondelete != fk_spec.ondelete:
                errors.append(
                    f"{tname}: FK {fk_spec.constrained_columns} expected ondelete={fk_spec.ondelete!r}, got {actual_ondelete!r}"
                )
            if dialect_name == "postgresql" and matched_fk.get("name") != fk_spec.pg_name:
                errors.append(
                    f"{tname}: FK {fk_spec.constrained_columns} expected name {fk_spec.pg_name!r}, got {matched_fk.get('name')!r}"
                )

        actual_uniques = inspector.get_unique_constraints(tname)
        expected_uq_names = {u.name for u in table_spec.uniques}
        expected_uq_cols = {u.column_names for u in table_spec.uniques}
        for u in actual_uniques:
            u_cols = tuple(u.get("column_names") or ())
            u_name = u.get("name")
            if dialect_name == "postgresql":
                if (u_name, u_cols) not in {(x.name, x.column_names) for x in table_spec.uniques}:
                    errors.append(f"{tname}: unexpected UNIQUE constraint {u_name!r} on {u_cols}")
            elif u_cols not in expected_uq_cols:
                errors.append(f"{tname}: unexpected UNIQUE constraint {u_name!r} on {u_cols}")

        for uq_spec in table_spec.uniques:
            if dialect_name == "postgresql":
                matched_uq = next(
                    (
                        u
                        for u in actual_uniques
                        if u.get("name") == uq_spec.name
                        and tuple(u.get("column_names") or ()) == uq_spec.column_names
                    ),
                    None,
                )
            else:
                matched_uq = next(
                    (
                        u
                        for u in actual_uniques
                        if tuple(u.get("column_names") or ()) == uq_spec.column_names
                    ),
                    None,
                )
            if matched_uq is None:
                errors.append(
                    f"{tname}: missing UNIQUE constraint {uq_spec.name!r} on {uq_spec.column_names}"
                )

        actual_checks = inspector.get_check_constraints(tname)
        expected_chk_names = {c.name.lower() for c in table_spec.checks}
        for chk in actual_checks:
            cname = (chk.get("name") or "").strip()
            if cname.lower() not in expected_chk_names:
                errors.append(
                    f"{tname}: unexpected CHECK constraint {cname!r} ({chk.get('sqltext')!r})"
                )
        for chk_spec in table_spec.checks:
            by_name = [
                c
                for c in actual_checks
                if (c.get("name") or "").strip().lower() == chk_spec.name.lower()
            ]
            if not by_name:
                errors.append(f"{tname}: missing CHECK constraint {chk_spec.name!r}")
                continue
            if (tname, chk_spec.name) in pg_unvalidated_checks:
                errors.append(f"{tname}: CHECK constraint {chk_spec.name!r} is NOT VALID")
                continue
            if not any(_check_validator(chk_spec.validator_key, c.get("sqltext")) for c in by_name):
                errors.append(
                    f"{tname}: CHECK constraint {chk_spec.name!r} failed semantic validation ({[c.get('sqltext') for c in by_name]!r})"
                )

        actual_indexes = inspector.get_indexes(tname)
        expected_idx_sigs = {(i.name, i.column_names, i.unique) for i in table_spec.indexes}
        for idx in actual_indexes:
            idx_name = idx.get("name")
            if idx.get("duplicates_constraint") or idx_name in expected_uq_names:
                continue
            idx_sig = (idx_name, tuple(idx.get("column_names") or ()), bool(idx.get("unique", False)))
            if idx_sig not in expected_idx_sigs:
                errors.append(
                    f"{tname}: unexpected index {idx_name!r} (cols={idx_sig[1]}, unique={idx_sig[2]})"
                )
        for idx_spec in table_spec.indexes:
            matched_idx = next(
                (
                    idx
                    for idx in actual_indexes
                    if idx.get("name") == idx_spec.name
                    and tuple(idx.get("column_names") or ()) == idx_spec.column_names
                    and bool(idx.get("unique", False)) == idx_spec.unique
                ),
                None,
            )
            if matched_idx is None:
                errors.append(
                    f"{tname}: missing index {idx_spec.name!r} (cols={idx_spec.column_names}, unique={idx_spec.unique})"
                )
                continue
            if dialect_name == "postgresql":
                meta = pg_index_meta.get((tname, idx_spec.name))
                if meta is None:
                    errors.append(f"{tname}: missing pg_index catalog metadata for {idx_spec.name!r}")
                else:
                    if not (meta["valid"] and meta["ready"] and meta["live"]):
                        errors.append(f"{tname}: index {idx_spec.name!r} is not valid/ready/live ({meta})")
                    if meta["partial"]:
                        errors.append(f"{tname}: partial index substitute rejected for {idx_spec.name!r}")
                    if meta["expression"]:
                        errors.append(f"{tname}: expression index substitute rejected for {idx_spec.name!r}")
                    if meta["amname"] != "btree":
                        errors.append(f"{tname}: unexpected index access method {meta['amname']!r} for {idx_spec.name!r}")
            elif (tname, idx_spec.name) in sqlite_partial_indexes:
                errors.append(f"{tname}: partial index substitute rejected for {idx_spec.name!r}")

    return errors


def _read_alembic_versions(sync_conn) -> Optional[list[str]]:
    inspector = inspect(sync_conn)
    if not inspector.has_table("alembic_version"):
        return None
    rows = sync_conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
    return [str(r[0]) for r in rows]


def verify_production_schema(sync_conn, *, expected_head: Optional[str] = None) -> str:
    """
    Fail-closed production schema gate executed at startup instead of create_all / ALTER TABLE.
    Requires BOTH:
      1. alembic_version table present with single row == application Alembic head.
      2. All 7 ORM tables and exact structural/semantic invariants verified.
    """
    target_head = expected_head or get_expected_alembic_head()
    versions = _read_alembic_versions(sync_conn)
    if versions is None:
        raise RuntimeError(
            "SCHEMA_MIGRATION_ERROR: alembic_version table is missing; "
            "run 'alembic upgrade head' before starting in production."
        )
    if len(versions) == 0:
        raise RuntimeError(
            f"SCHEMA_MIGRATION_ERROR: alembic_version table is empty; expected head {target_head!r}."
        )
    if len(versions) > 1:
        raise RuntimeError(
            f"SCHEMA_MIGRATION_ERROR: alembic_version contains multiple revisions {versions!r}; expected single head {target_head!r}."
        )
    current_rev = versions[0]
    if current_rev != target_head:
        raise RuntimeError(
            f"SCHEMA_MIGRATION_ERROR: database Alembic revision {current_rev!r} does not match expected head {target_head!r}; run 'alembic upgrade head'."
        )

    invariant_errors = collect_schema_invariant_errors(
        sync_conn,
        expected_tables=_schema_tables_for_revision(target_head),
    )
    if invariant_errors:
        raise RuntimeError(
            "SCHEMA_MIGRATION_ERROR: production schema invariants failed despite matching revision "
            f"{current_rev!r}: " + "; ".join(invariant_errors)
        )
    return current_rev


def verify_brownfield_database(sync_conn, *, expected_head: Optional[str] = None) -> dict[str, Any]:
    """
    Conservative read-only verification prior to stamping an existing pre-Alembic database.
    Refuses if any table, column, default, nullability, FK, PK, unique constraint,
    CHECK semantics, or index is missing or invalid, or if alembic_version holds a conflicting revision.
    """
    target_head = expected_head or get_expected_alembic_head()
    expected_tables = _schema_tables_for_revision(target_head)
    errors: list[str] = []

    versions = _read_alembic_versions(sync_conn)
    alembic_state = "missing"
    already_at_head = False
    if versions is not None:
        if len(versions) == 0:
            alembic_state = "empty"
        elif len(versions) == 1 and versions[0] == target_head:
            alembic_state = "at_head"
            already_at_head = True
        else:
            alembic_state = f"conflicting:{versions!r}"
            errors.append(
                f"alembic_version already contains non-head revision state {versions!r} (expected absent, empty, or {target_head!r})"
            )

    errors.extend(collect_schema_invariant_errors(sync_conn, expected_tables=expected_tables))
    if errors:
        raise RuntimeError(
            "BROWNFIELD_STAMP_REFUSED: database failed conservative pre-stamp verification: "
            + "; ".join(errors)
        )

    return {
        "verified": True,
        "expected_head": target_head,
        "alembic_version_state": alembic_state,
        "already_at_head": already_at_head,
        "table_count": len(expected_tables),
    }


def _resolve_cli_db_config(environ: Optional[Mapping[str, str]] = None) -> DatabaseConfigSnapshot:
    env_map = dict(environ) if environ is not None else dict(os.environ)
    return resolve_database_config(
        env=env_map.get("ENVIRONMENT"),
        database_url=env_map.get("DATABASE_URL"),
        db_ssl_mode=env_map.get("DB_SSL_MODE"),
        db_ssl_root_cert=env_map.get("DB_SSL_ROOT_CERT"),
    )


async def _run_readonly_migration_check(
    db_cfg: DatabaseConfigSnapshot,
    mode: str,
    expected_head: str,
) -> dict[str, Any]:
    opts = configure_engine_options(db_cfg.normalized_url, db_config=db_cfg)
    for pool_kw in ("pool_size", "max_overflow", "pool_timeout"):
        opts.pop(pool_kw, None)
    opts["poolclass"] = pool.NullPool
    eng = create_async_engine(db_cfg.normalized_url, **opts)
    attach_sqlite_foreign_key_listener(eng)
    try:
        async with eng.connect() as conn:
            if mode == "verify-prod":
                rev = await conn.run_sync(verify_production_schema, expected_head=expected_head)
                return {"verified": True, "revision": rev, "target": db_cfg.redacted_target}
            res = await conn.run_sync(verify_brownfield_database, expected_head=expected_head)
            res["target"] = db_cfg.redacted_target
            return res
    finally:
        await eng.dispose()


def stamp_verified_brownfield_database(
    *,
    environ: Optional[Mapping[str, str]] = None,
    alembic_ini_path: Optional[Path] = None,
    script_location: Optional[Path] = None,
    target_revision: Optional[str] = None,
) -> dict[str, Any]:
    """
    Strictly verifies an existing PostgreSQL database before stamping the verified revision.
    Never creates/alters application tables and leaves the DB untouched if any invariant fails.
    """
    env_map = dict(environ or os.environ)
    db_cfg = _resolve_cli_db_config(env_map)
    cfg = get_alembic_config(
        alembic_ini_path=alembic_ini_path,
        script_location=script_location,
        database_url=db_cfg.normalized_url,
        environ=env_map,
    )
    expected_rev = target_revision or get_expected_alembic_head(cfg)

    report = asyncio.run(_run_readonly_migration_check(db_cfg, "verify-brownfield", expected_rev))
    if report["already_at_head"]:
        return {**report, "stamped": False}

    command.stamp(cfg, expected_rev)
    post = asyncio.run(_run_readonly_migration_check(db_cfg, "verify-prod", expected_rev))
    return {
        "verified": True,
        "expected_head": expected_rev,
        "stamped": True,
        "post_verify_revision": post["revision"],
        "target": db_cfg.redacted_target,
    }


def verify_production_database_cli(
    *,
    environ: Optional[Mapping[str, str]] = None,
    alembic_ini_path: Optional[Path] = None,
    script_location: Optional[Path] = None,
) -> dict[str, Any]:
    env_map = dict(environ or os.environ)
    db_cfg = _resolve_cli_db_config(env_map)
    cfg = get_alembic_config(
        alembic_ini_path=alembic_ini_path,
        script_location=script_location,
        database_url=db_cfg.normalized_url,
        environ=env_map,
    )
    expected_head = get_expected_alembic_head(cfg)
    return asyncio.run(_run_readonly_migration_check(db_cfg, "verify-prod", expected_head))


def verify_brownfield_database_cli(
    *,
    environ: Optional[Mapping[str, str]] = None,
    alembic_ini_path: Optional[Path] = None,
    script_location: Optional[Path] = None,
    target_revision: Optional[str] = None,
) -> dict[str, Any]:
    env_map = dict(environ or os.environ)
    db_cfg = _resolve_cli_db_config(env_map)
    cfg = get_alembic_config(
        alembic_ini_path=alembic_ini_path,
        script_location=script_location,
        database_url=db_cfg.normalized_url,
        environ=env_map,
    )
    expected_rev = target_revision or get_expected_alembic_head(cfg)
    return asyncio.run(_run_readonly_migration_check(db_cfg, "verify-brownfield", expected_rev))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage 3.2 Alembic production verification & conservative brownfield stamp CLI."
    )
    parser.add_argument(
        "action",
        choices=("verify-prod", "verify-brownfield", "stamp-brownfield"),
        help="Read-only verification or verified brownfield stamp operation.",
    )
    parser.add_argument(
        "--legacy-0001",
        action="store_true",
        help="Verify/stamp an unversioned legacy 0001 schema (without 0002 retention indexes) before running 'alembic upgrade head'.",
    )
    args = parser.parse_args(argv)
    target_rev = LEGACY_0001_REVISION if args.legacy_0001 else None
    try:
        if args.action == "verify-prod":
            if args.legacy_0001:
                raise ValueError("--legacy-0001 is only valid with verify-brownfield or stamp-brownfield")
            out = verify_production_database_cli()
        elif args.action == "verify-brownfield":
            out = verify_brownfield_database_cli(target_revision=target_rev)
        else:
            out = stamp_verified_brownfield_database(target_revision=target_rev)
        print(json.dumps(out, sort_keys=True))
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
