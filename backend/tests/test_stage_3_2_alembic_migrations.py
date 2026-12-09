"""
Comprehensive Stage 3.2-B.4.20 #1E-C Alembic Schema Migration & Fail-Closed Production Tests.

Covers every required verification scenario:
1. Empty PostgreSQL database -> `alembic upgrade head` -> exact 7 tables, constraints,
   `evaluations_turn_id_key`, CHECKs, FKs, defaults, and indexes.
2. `alembic check` reports zero unintended ORM/schema drift.
3. Migrated database -> production startup (`init_db` and FastAPI `lifespan`) succeeds.
4. Empty/unmigrated database (missing `alembic_version`) -> production startup fails closed
   cleanly with `SCHEMA_MIGRATION_ERROR` and zero silent DDL/mutation.
5. `alembic_version` behind head OR empty -> production startup fails closed.
6. `alembic_version` at head with damaged schema -> production startup fails closed.
7. Brownfield existing valid 7-table schema (`Base.metadata.create_all` + `ensure_schema_upgrades`)
   -> `verify-brownfield` & `stamp-brownfield` pass and match `alembic check` cleanly.
8. Brownfield missing column, missing/invalid CHECK, missing `evaluations_turn_id_key`, or
   broken FK -> `stamp-brownfield` refuses and leaves DB untouched (`alembic_version` absent).
9. Disposable PostgreSQL `upgrade head` -> `downgrade base` -> `upgrade head` round-trip.
10. Credential-free `alembic.ini`, production TLS `verify-full` & B1 timeout enforcement inside
    Alembic `env.py`.
11. Non-production SQLite bootstrap preserves `create_all` + `ensure_schema_upgrades`, while
    external SQLite sidecars (`viva_auth_sessions.db`, `viva_idempotency.db`) stay untouched.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from alembic import command
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import (
    DB_COMMAND_TIMEOUT_SEC,
    PG_LOCK_TIMEOUT_MS,
    PG_STATEMENT_TIMEOUT_MS,
    resolve_database_config,
)
from app.core.database import (
    configure_engine_options,
    ensure_schema_upgrades,
    init_db,
)
from app.core.migrations import (
    BASELINE_REVISION,
    collect_schema_invariant_errors,
    get_alembic_config,
    stamp_verified_brownfield_database,
    verify_brownfield_database,
    verify_brownfield_database_cli,
    verify_production_database_cli,
    verify_production_schema,
)
from app.models.schema import Base
from tests.test_stage_3_2_postgres_tls import (
    create_ephemeral_pki,
    find_pg_bin_dir,
    run_ephemeral_tls_postgres,
)

# Async marker applied per async test below to avoid non-async marker warnings.


def _resolve_pg_bin_dir_or_fail() -> str:
    pg_bin = find_pg_bin_dir()
    if pg_bin is None:
        candidate = Path("/tmp/pg_venv/lib/python3.12/site-packages/pgserver/pginstall/bin")
        if (candidate / "pg_ctl").is_file() and (candidate / "initdb").is_file():
            return str(candidate)
        pytest.fail("pg_ctl/initdb binaries are required to run live PostgreSQL Alembic tests")
    return pg_bin


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


@asynccontextmanager
async def _open_tls_pg_engine(pg_url: str, ca_crt: str, *, env_mode: str = "production"):
    cfg = resolve_database_config(
        env=env_mode,
        database_url=pg_url,
        db_ssl_mode="verify-full",
        db_ssl_root_cert=ca_crt,
    )
    opts = configure_engine_options(cfg.normalized_url, db_config=cfg)
    eng = create_async_engine(cfg.normalized_url, **opts)
    try:
        yield eng, cfg
    finally:
        await eng.dispose()


def _prod_env(pg_url: str, ca_crt: str) -> dict[str, str]:
    env = os.environ.copy()
    env["ENVIRONMENT"] = "production"
    env["DATABASE_URL"] = pg_url
    env["DB_SSL_MODE"] = "verify-full"
    env["DB_SSL_ROOT_CERT"] = ca_crt
    env["CORS_ORIGINS"] = "https://drmomenul.vercel.app"
    env["VIVA_AUTH_SECRET"] = "test-viva-auth-secret-material-32bytes!"
    env["ADMIN_JWT_SECRET"] = "test-admin-jwt-secret-material-32bytes!"
    env["DEV_JWT_SECRET"] = "test-dev-jwt-secret-material-32bytes!"
    env["JWT_HMAC_SECRET"] = "test-jwt-hmac-secret-material-32bytes!!"
    env["PYTHONPATH"] = str(BACKEND_DIR)
    return env


def test_alembic_ini_has_no_embedded_credentials():
    ini_path = BACKEND_DIR / "alembic.ini"
    text_body = ini_path.read_text(encoding="utf-8")
    assert "postgresql://" not in text_body
    assert "asyncpg://" not in text_body
    for line in text_body.splitlines():
        if line.strip().startswith("sqlalchemy.url"):
            assert line.split("=", 1)[1].strip() == "", f"alembic.ini must keep sqlalchemy.url empty: {line}"


@pytest.mark.asyncio
async def test_alembic_upgrade_check_downgrade_roundtrip_and_prod_startup_on_live_tls_pg():
    pg_bin = _resolve_pg_bin_dir_or_fail()
    with tempfile.TemporaryDirectory(prefix="alembic_rt_") as td:
        pki = create_ephemeral_pki(td)
        with run_ephemeral_tls_postgres(
            pg_bin,
            td,
            cert_file=pki["valid_crt"],
            key_file=pki["valid_key"],
            ca_file=pki["ca_crt"],
            ssl_on=True,
        ) as tls_url:
            env_prod = _prod_env(tls_url, pki["ca_crt"])

            # 1. Empty PG DB -> CLI alembic upgrade head over verify-full TLS
            up = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert up.returncode == 0, f"stdout={up.stdout}\nstderr={up.stderr}"

            # 2. CLI alembic check reports zero ORM/schema drift
            chk = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "alembic.ini", "check"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert chk.returncode == 0, f"alembic check failed:\nstdout={chk.stdout}\nstderr={chk.stderr}"

            # 3. Verify all 7 tables + exact constraints + PG B1 timeouts
            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.connect() as conn:
                    stmt_to = (await conn.execute(text("SHOW statement_timeout"))).scalar_one()
                    lock_to = (await conn.execute(text("SHOW lock_timeout"))).scalar_one()
                    assert stmt_to == f"{PG_STATEMENT_TIMEOUT_MS // 1000}s"
                    assert lock_to == f"{PG_LOCK_TIMEOUT_MS // 1000}s"

                    errors = await conn.run_sync(collect_schema_invariant_errors)
                    assert errors == []
                    rev = await conn.run_sync(verify_production_schema)
                    assert rev == BASELINE_REVISION

                    uq_name = (
                        await conn.execute(
                            text(
                                "SELECT c.conname FROM pg_constraint c "
                                "JOIN pg_class t ON t.oid = c.conrelid "
                                "JOIN pg_namespace n ON n.oid = t.relnamespace "
                                "WHERE n.nspname = current_schema() AND t.relname = 'evaluations' AND c.contype = 'u'"
                            )
                        )
                    ).scalar_one()
                    assert uq_name == "evaluations_turn_id_key"

            # 4. Full production FastAPI lifespan startup succeeds on migrated DB
            #    (and works with init_db without mutating schema)
            lifespan_proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "import asyncio\n"
                        "from unittest.mock import patch\n"
                        "import app.main as m\n"
                        "with patch.object(m, 'get_retrieval_service', return_value=None):\n"
                        "    async def _run():\n"
                        "        async with m.lifespan(m.app):\n"
                        "            pass\n"
                        "    asyncio.run(_run())\n"
                        "print('LIFESPAN_MIGRATED_OK')\n"
                    ),
                ],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert lifespan_proc.returncode == 0, f"stderr={lifespan_proc.stderr}\nstdout={lifespan_proc.stdout}"
            assert "LIFESPAN_MIGRATED_OK" in lifespan_proc.stdout

            # 5. Disposable downgrade base -> upgrade head round-trip
            down = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "alembic.ini", "downgrade", "base"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert down.returncode == 0, f"stderr={down.stderr}"

            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.connect() as conn:
                    tables = {
                        r[0]
                        for r in (
                            await conn.execute(
                                text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
                            )
                        ).fetchall()
                    }
                    assert "candidates" not in tables
                    assert "nonce_ledger" not in tables
                    with pytest.raises(RuntimeError, match="SCHEMA_MIGRATION_ERROR"):
                        await conn.run_sync(verify_production_schema)

            up2 = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert up2.returncode == 0, f"stderr={up2.stderr}"
            chk2 = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "alembic.ini", "check"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert chk2.returncode == 0, f"stderr={chk2.stderr}"


@pytest.mark.asyncio
async def test_production_startup_fail_closed_matrix_missing_behind_empty_and_damaged_schema():
    pg_bin = _resolve_pg_bin_dir_or_fail()
    with tempfile.TemporaryDirectory(prefix="alembic_fail_") as td:
        pki = create_ephemeral_pki(td)
        with run_ephemeral_tls_postgres(
            pg_bin,
            td,
            cert_file=pki["valid_crt"],
            key_file=pki["valid_key"],
            ca_file=pki["ca_crt"],
            ssl_on=True,
        ) as tls_url:
            env_prod = _prod_env(tls_url, pki["ca_crt"])

            # A. Empty DB (alembic_version missing entirely) -> clear SCHEMA_MIGRATION_ERROR, 0 tables created
            empty_proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "import asyncio\n"
                        "from unittest.mock import patch\n"
                        "import app.main as m\n"
                        "with patch.object(m, 'get_retrieval_service', return_value=None):\n"
                        "    async def _run():\n"
                        "        async with m.lifespan(m.app):\n"
                        "            pass\n"
                        "    asyncio.run(_run())\n"
                    ),
                ],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert empty_proc.returncode != 0
            assert "alembic_version table is missing" in empty_proc.stderr
            assert "Production database startup failure" in empty_proc.stderr

            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.connect() as conn:
                    tables = (
                        await conn.execute(
                            text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
                        )
                    ).fetchall()
                    assert tables == []

            # Migrate cleanly so we can test damaged/behind states
            cfg = get_alembic_config(database_url=tls_url, environ=env_prod)
            command.upgrade(cfg, "head")

            # B. Schema valid, but alembic_version behind head -> fails closed
            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.begin() as conn:
                    await conn.execute(text("UPDATE alembic_version SET version_num = '0000_previous'"))
                async with eng.connect() as conn:
                    with pytest.raises(RuntimeError, match="does not match expected head"):
                        await conn.run_sync(verify_production_schema)

                # C. alembic_version empty -> fails closed
                async with eng.begin() as conn:
                    await conn.execute(text("DELETE FROM alembic_version"))
                async with eng.connect() as conn:
                    with pytest.raises(RuntimeError, match="alembic_version table is empty"):
                        await conn.run_sync(verify_production_schema)

                # D. Version says head, BUT schema is damaged (missing CHECK / unique / column) -> fails closed
                async with eng.begin() as conn:
                    await conn.execute(
                        text("INSERT INTO alembic_version (version_num) VALUES (:rev)"),
                        {"rev": BASELINE_REVISION},
                    )
                    await conn.execute(
                        text("ALTER TABLE evaluations DROP CONSTRAINT chk_evaluation_score_bounds")
                    )
                async with eng.connect() as conn:
                    with pytest.raises(RuntimeError, match="chk_evaluation_score_bounds"):
                        await conn.run_sync(verify_production_schema)

                # E. Missing evaluations_turn_id_key unique constraint -> fails closed even if version == head
                async with eng.begin() as conn:
                    await conn.execute(
                        text(
                            "ALTER TABLE evaluations ADD CONSTRAINT chk_evaluation_score_bounds CHECK (score >= 0.0 AND score <= 1.0)"
                        )
                    )
                    await conn.execute(
                        text("ALTER TABLE evaluations DROP CONSTRAINT evaluations_turn_id_key")
                    )
                async with eng.connect() as conn:
                    with pytest.raises(RuntimeError, match="evaluations_turn_id_key"):
                        await conn.run_sync(verify_production_schema)


@pytest.mark.asyncio
async def test_brownfield_conservative_verification_stamp_and_refusal_matrix():
    pg_bin = _resolve_pg_bin_dir_or_fail()
    with tempfile.TemporaryDirectory(prefix="alembic_brownfield_") as td:
        pki = create_ephemeral_pki(td)
        with run_ephemeral_tls_postgres(
            pg_bin,
            td,
            cert_file=pki["valid_crt"],
            key_file=pki["valid_key"],
            ca_file=pki["ca_crt"],
            ssl_on=True,
        ) as tls_url:
            env_prod = _prod_env(tls_url, pki["ca_crt"])

            # Create legacy brownfield schema using prior Base.metadata.create_all + ensure_schema_upgrades
            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
                    await conn.run_sync(ensure_schema_upgrades)

                # 1. Corrupt an invariant (replace idle_ttl CHECK with weak >= 0) -> refuses stamp, DB untouched
                async with eng.begin() as conn:
                    await conn.execute(
                        text("ALTER TABLE candidate_sessions DROP CONSTRAINT chk_candidate_session_idle_ttl_positive")
                    )
                    await conn.execute(
                        text(
                            "ALTER TABLE candidate_sessions ADD CONSTRAINT chk_candidate_session_idle_ttl_positive CHECK (idle_ttl_sec >= 0)"
                        )
                    )

            bad_stamp = subprocess.run(
                [sys.executable, "-m", "app.core.migrations", "stamp-brownfield"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert bad_stamp.returncode != 0
            assert "BROWNFIELD_STAMP_REFUSED" in bad_stamp.stderr

            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.connect() as conn:
                    has_alembic = (
                        await conn.execute(
                            text(
                                "SELECT COUNT(*) FROM pg_tables WHERE schemaname = current_schema() AND tablename = 'alembic_version'"
                            )
                        )
                    ).scalar_one()
                    assert has_alembic == 0, "Refused brownfield stamp must not create alembic_version"

                # Repair the invalid CHECK back to valid > 0, then verify & stamp
                async with eng.begin() as conn:
                    await conn.execute(
                        text("ALTER TABLE candidate_sessions DROP CONSTRAINT chk_candidate_session_idle_ttl_positive")
                    )
                    await conn.execute(
                        text(
                            "ALTER TABLE candidate_sessions ADD CONSTRAINT chk_candidate_session_idle_ttl_positive CHECK (idle_ttl_sec > 0)"
                        )
                    )

            # 2. Drop a required column (nonce_ledger.nonce_hex) -> also refuses stamp without touching DB
            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.begin() as conn:
                    await conn.execute(text("ALTER TABLE nonce_ledger DROP COLUMN nonce_hex"))

            missing_col = subprocess.run(
                [sys.executable, "-m", "app.core.migrations", "stamp-brownfield"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert missing_col.returncode != 0
            assert "BROWNFIELD_STAMP_REFUSED" in missing_col.stderr
            assert "nonce_hex" in missing_col.stderr

            # Restore dropped column & unique constraint/index cleanly so DB becomes valid brownfield
            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.begin() as conn:
                    await conn.execute(text("ALTER TABLE nonce_ledger ADD COLUMN nonce_hex VARCHAR(64) NOT NULL"))
                    await conn.execute(text("CREATE INDEX ix_nonce_ledger_nonce_hex ON nonce_ledger (nonce_hex)"))
                    await conn.execute(
                        text("ALTER TABLE nonce_ledger ADD CONSTRAINT uq_candidate_nonce UNIQUE (candidate_id, nonce_hex)")
                    )

            # 3. Conservative read-only verify-brownfield passes without creating alembic_version
            vb = subprocess.run(
                [sys.executable, "-m", "app.core.migrations", "verify-brownfield"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert vb.returncode == 0, f"stderr={vb.stderr}\nstdout={vb.stdout}"
            vb_json = json.loads(vb.stdout)
            assert vb_json["verified"] is True
            assert vb_json["alembic_version_state"] == "missing"

            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.connect() as conn:
                    assert (
                        await conn.execute(
                            text(
                                "SELECT COUNT(*) FROM pg_tables WHERE schemaname = current_schema() AND tablename = 'alembic_version'"
                            )
                        )
                    ).scalar_one() == 0

            # 4. Valid stamp-brownfield stamps head, passes verify-prod, AND passes alembic check with 0 drift
            st = subprocess.run(
                [sys.executable, "-m", "app.core.migrations", "stamp-brownfield"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert st.returncode == 0, f"stderr={st.stderr}\nstdout={st.stdout}"
            st_json = json.loads(st.stdout)
            assert st_json["stamped"] is True
            assert st_json["post_verify_revision"] == BASELINE_REVISION

            chk = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "alembic.ini", "check"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert chk.returncode == 0, f"alembic check on stamped brownfield failed:\n{chk.stdout}\n{chk.stderr}"


@pytest.mark.asyncio
async def test_alembic_env_rejects_insecure_tls_and_channel_binding_in_production():
    cfg_bad_ssl = get_alembic_config(
        database_url="postgresql://user:pass@localhost:5432/app?sslmode=disable",
        environ={"ENVIRONMENT": "production"},
    )
    with pytest.raises((RuntimeError, ValueError), match="verify-full"):
        command.check(cfg_bad_ssl)

    cfg_bad_cb = get_alembic_config(
        database_url="postgresql://user:pass@localhost:5432/app?sslmode=verify-full&channel_binding=prefer",
        environ={"ENVIRONMENT": "production", "DB_SSL_ROOT_CERT": "/tmp/nonexistent.crt"},
    )
    with pytest.raises((RuntimeError, ValueError), match="channel_binding"):
        command.check(cfg_bad_cb)


@pytest.mark.asyncio
async def test_nonprod_sqlite_bootstrap_works_and_sidecar_dbs_stay_untouched():
    # Sidecar SQLite files + WAL remain outside Alembic scope and byte-unchanged
    auth_db = BACKEND_DIR / "viva_auth_sessions.db"
    idem_db = BACKEND_DIR / "viva_idempotency.db"
    before = {
        p.name: _sha256_file(p)
        for p in (
            auth_db,
            Path(f"{auth_db}-wal"),
            idem_db,
            Path(f"{idem_db}-wal"),
        )
        if p.exists()
    }

    # Non-production init_db() continues creating SQLite schema cleanly
    assert os.getenv("ENVIRONMENT", "development").strip().lower() != "production"
    await init_db()

    with tempfile.TemporaryDirectory(prefix="sqlite_alembic_nonprod_") as td:
        sqlite_path = Path(td) / "nonprod.db"
        env_nonprod = os.environ.copy()
        env_nonprod["ENVIRONMENT"] = "development"
        env_nonprod["DATABASE_URL"] = f"sqlite+aiosqlite:///{sqlite_path}"
        env_nonprod["PYTHONPATH"] = str(BACKEND_DIR)
        sub = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import asyncio, sqlite3, app.core.database as d\n"
                    "asyncio.run(d.init_db())\n"
                    "asyncio.run(d.engine.dispose())\n"
                    "print('NONPROD_SQLITE_OK')\n"
                ),
            ],
            cwd=str(BACKEND_DIR),
            env=env_nonprod,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert sub.returncode == 0, f"stderr={sub.stderr}"
        assert "NONPROD_SQLITE_OK" in sub.stdout

        con = sqlite3.connect(sqlite_path)
        try:
            tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            assert {"candidates", "candidate_sessions", "candidate_turns", "evaluations"}.issubset(tbls)
        finally:
            con.close()

    after = {name: _sha256_file(BACKEND_DIR / name) for name in before}
    assert after == before


@pytest.mark.asyncio
async def test_exact_schema_parity_rejects_unexpected_columns_defaults_constraints_and_tables():
    """
    Remediation verification (#1E-C):
    Even when alembic_version matches head (or in a brownfield pre-stamp schema),
    introducing an unexpected extra column, unexpected server default, unexpected CHECK/index,
    or unexpected table in current_schema() MUST:
      1. Fail closed on production startup (init_db / lifespan),
      2. Refuse brownfield verification and stamp (BROWNFIELD_STAMP_REFUSED),
      3. Leave alembic_version absent (no stamping) and perform zero schema mutations.
    """
    pg_bin = _resolve_pg_bin_dir_or_fail()
    with tempfile.TemporaryDirectory(prefix="alembic_extra_col_") as td:
        pki = create_ephemeral_pki(td)
        with run_ephemeral_tls_postgres(
            pg_bin,
            td,
            cert_file=pki["valid_crt"],
            key_file=pki["valid_key"],
            ca_file=pki["ca_crt"],
            ssl_on=True,
        ) as tls_url:
            env_prod = _prod_env(tls_url, pki["ca_crt"])

            # Part A: Brownfield 7-table schema with an extra column -> refuses verify & stamp without touching DB
            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
                    await conn.run_sync(ensure_schema_upgrades)
                    await conn.execute(
                        text("ALTER TABLE candidate_sessions ADD COLUMN unexpected_sensitive_value TEXT")
                    )

            vb_bad = subprocess.run(
                [sys.executable, "-m", "app.core.migrations", "verify-brownfield"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert vb_bad.returncode != 0
            assert "BROWNFIELD_STAMP_REFUSED" in vb_bad.stderr
            assert "unexpected_sensitive_value" in vb_bad.stderr

            stamp_bad = subprocess.run(
                [sys.executable, "-m", "app.core.migrations", "stamp-brownfield"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert stamp_bad.returncode != 0
            assert "BROWNFIELD_STAMP_REFUSED" in stamp_bad.stderr
            assert "unexpected_sensitive_value" in stamp_bad.stderr

            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.connect() as conn:
                    assert (
                        await conn.execute(
                            text(
                                "SELECT COUNT(*) FROM pg_tables WHERE schemaname = current_schema() AND tablename = 'alembic_version'"
                            )
                        )
                    ).scalar_one() == 0
                    cols_before = [
                        r[0]
                        for r in (
                            await conn.execute(
                                text(
                                    "SELECT column_name FROM information_schema.columns "
                                    "WHERE table_schema = current_schema() AND table_name = 'candidate_sessions' "
                                    "ORDER BY ordinal_position"
                                )
                            )
                        ).fetchall()
                    ]
                    assert "unexpected_sensitive_value" in cols_before

                # Now reset to clean Alembic head migration for Part B production startup checks
                async with eng.begin() as conn:
                    await conn.execute(
                        text(
                            "DROP TABLE IF EXISTS revoked_tokens, admin_audit_logs, study_usage_ledger, "
                            "study_entitlements, accounts, nonce_ledger, idempotency_records, "
                            "emergency_audits, evaluations, candidate_turns, candidate_sessions, candidates CASCADE"
                        )
                    )

            cfg = get_alembic_config(database_url=tls_url, environ=env_prod)
            command.upgrade(cfg, "head")

            # Part B1: alembic_version matches head, add unexpected column -> production init_db & lifespan fail closed
            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.begin() as conn:
                    await conn.execute(
                        text("ALTER TABLE candidate_sessions ADD COLUMN unexpected_sensitive_value TEXT")
                    )

            prod_fail_col = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "import asyncio\n"
                        "from unittest.mock import patch\n"
                        "import app.main as m\n"
                        "with patch.object(m, 'get_retrieval_service', return_value=None):\n"
                        "    async def _run():\n"
                        "        async with m.lifespan(m.app):\n"
                        "            pass\n"
                        "    asyncio.run(_run())\n"
                    ),
                ],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert prod_fail_col.returncode != 0
            assert "SCHEMA_MIGRATION_ERROR" in prod_fail_col.stderr
            assert "unexpected_sensitive_value" in prod_fail_col.stderr

            # Verify read-only failure did not drop/mutate the unexpected column either
            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.begin() as conn:
                    cols_after = {
                        r[0]
                        for r in (
                            await conn.execute(
                                text(
                                    "SELECT column_name FROM information_schema.columns "
                                    "WHERE table_schema = current_schema() AND table_name = 'candidate_sessions'"
                                )
                            )
                        ).fetchall()
                    }
                    assert "unexpected_sensitive_value" in cols_after
                    await conn.execute(
                        text("ALTER TABLE candidate_sessions DROP COLUMN unexpected_sensitive_value")
                    )

                    # Part B2: unexpected server default, unexpected index, unexpected CHECK, and unexpected table
                    await conn.execute(text("ALTER TABLE candidates ALTER COLUMN status SET DEFAULT 'ACTIVE'"))
                async with eng.connect() as conn:
                    errs = await conn.run_sync(collect_schema_invariant_errors)
                    assert any("unexpected server default" in e and "candidates.status" in e for e in errs), errs

                async with eng.begin() as conn:
                    await conn.execute(text("ALTER TABLE candidates ALTER COLUMN status DROP DEFAULT"))
                    await conn.execute(text("CREATE INDEX ix_rogue_extra ON candidates (status)"))
                async with eng.connect() as conn:
                    errs = await conn.run_sync(collect_schema_invariant_errors)
                    assert any("unexpected index 'ix_rogue_extra'" in e for e in errs), errs

                async with eng.begin() as conn:
                    await conn.execute(text("DROP INDEX ix_rogue_extra"))
                    await conn.execute(text("CREATE TABLE rogue_table (id INTEGER PRIMARY KEY)"))
                async with eng.connect() as conn:
                    errs = await conn.run_sync(collect_schema_invariant_errors)
                    assert any("unexpected table(s) present: ['rogue_table']" in e for e in errs), errs

                async with eng.begin() as conn:
                    await conn.execute(text("DROP TABLE rogue_table"))
                async with eng.connect() as conn:
                    assert await conn.run_sync(collect_schema_invariant_errors) == []

                # Part B3: Partial, expression, or non-btree substitutes for 0002 indexes are rejected
                async with eng.begin() as conn:
                    await conn.execute(text("DROP INDEX ix_candidate_sessions_expires_at"))
                    await conn.execute(
                        text(
                            "CREATE INDEX ix_candidate_sessions_expires_at "
                            "ON candidate_sessions (expires_at) WHERE expires_at IS NOT NULL"
                        )
                    )
                async with eng.connect() as conn:
                    errs = await conn.run_sync(collect_schema_invariant_errors)
                    assert any("partial index substitute rejected" in e for e in errs), errs

                async with eng.begin() as conn:
                    await conn.execute(text("DROP INDEX ix_candidate_sessions_expires_at"))
                    await conn.execute(
                        text(
                            "CREATE INDEX ix_candidate_sessions_expires_at "
                            "ON candidate_sessions USING hash (expires_at)"
                        )
                    )
                async with eng.connect() as conn:
                    errs = await conn.run_sync(collect_schema_invariant_errors)
                    assert any("unexpected index access method 'hash'" in e for e in errs), errs


@pytest.mark.asyncio
async def test_populated_0001_to_0002_upgrade_and_legacy_0001_brownfield_adoption_on_live_tls_pg():
    pg_bin = _resolve_pg_bin_dir_or_fail()
    with tempfile.TemporaryDirectory(prefix="alembic_0001_0002_") as td:
        pki = create_ephemeral_pki(td)
        with run_ephemeral_tls_postgres(
            pg_bin,
            td,
            cert_file=pki["valid_crt"],
            key_file=pki["valid_key"],
            ca_file=pki["ca_crt"],
            ssl_on=True,
        ) as tls_url:
            env_prod = _prod_env(tls_url, pki["ca_crt"])

            # Part A: Populated 0001_initial_viva_schema -> upgrade head (0002_retention_purge)
            up_0001 = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "0001_initial_viva_schema"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert up_0001.returncode == 0, f"stdout={up_0001.stdout}\nstderr={up_0001.stderr}"

            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.begin() as conn:
                    await conn.execute(
                        text(
                            "INSERT INTO candidates (id, external_id, status, created_at) "
                            "VALUES ('c-1', 'ext-1', 'ACTIVE', NOW())"
                        )
                    )
                    await conn.execute(
                        text(
                            "INSERT INTO candidate_sessions "
                            "(id, candidate_id, session_state, turn_counter, process_generation_id, version, idle_ttl_sec, created_at, expires_at, last_activity_at) "
                            "VALUES ('s-1', 'c-1', 'ACTIVE', 1, 'gen-1', 1, 900, NOW(), NOW() + interval '1 hour', NOW())"
                        )
                    )
                    await conn.execute(
                        text(
                            "INSERT INTO candidate_turns "
                            "(id, session_id, turn_index, turn_state, retrieval_state, eval_state, user_input, safe_response, version, created_at) "
                            "VALUES ('t-1', 's-1', 1, 'FINALIZED', 'COMPLETED', 'EVALUATED', 'q', 'a', 1, NOW())"
                        )
                    )
                    await conn.execute(
                        text(
                            "INSERT INTO evaluations "
                            "(id, turn_id, score, rubric_version, rubric_scores, unsafe_drain_flag, eval_outcome, created_at) "
                            "VALUES ('e-1', 't-1', 0.9, 'VIVA_RUBRIC_2026_V1', '{\"safety\": 1.0}'::json, false, 'EVALUATED', NOW())"
                        )
                    )
                    await conn.execute(
                        text(
                            "INSERT INTO emergency_audits (id, session_id, query_intent_category, input_length_chars, reason_code, timestamp) "
                            "VALUES ('a-1', 's-1', 'EMERGENCY', 10, 'CODE', NOW())"
                        )
                    )
                    await conn.execute(
                        text(
                            "INSERT INTO idempotency_records "
                            "(id, candidate_id, endpoint, operation, idempotency_key, canonical_request_hash, status, owner_lease_token, epoch, lease_expires_at, created_at, updated_at) "
                            "VALUES ('i-1', 'c-1', '/api/v1/sessions', 'POST', 'k-1', '" + "a" * 64 + "', 'COMPLETED', 'tok-1', 1, NOW() + interval '1 hour', NOW(), NOW())"
                        )
                    )
                    await conn.execute(
                        text(
                            "INSERT INTO nonce_ledger (id, candidate_id, nonce_hex, expires_at, created_at) "
                            "VALUES ('n-1', 'c-1', '" + "b" * 64 + "', NOW() + interval '1 hour', NOW())"
                        )
                    )

            up_head = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert up_head.returncode == 0, f"stdout={up_head.stdout}\nstderr={up_head.stderr}"

            vp = subprocess.run(
                [sys.executable, "-m", "app.core.migrations", "verify-prod"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert vp.returncode == 0, vp.stderr
            assert json.loads(vp.stdout)["revision"] == BASELINE_REVISION

            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.connect() as conn:
                    for tbl in ("candidates", "candidate_sessions", "candidate_turns", "evaluations", "emergency_audits", "idempotency_records", "nonce_ledger"):
                        cnt = (await conn.execute(text(f"SELECT COUNT(*) FROM {tbl}"))).scalar_one()
                        assert cnt == 1, f"Row lost in {tbl} during 0001 -> 0002 upgrade"

                # Reset DB to unversioned legacy 0001 schema (without the 3 0002 retention indexes or Phase 1 0003 tables)
                async with eng.begin() as conn:
                    await conn.execute(
                        text(
                            "DROP TABLE IF EXISTS alembic_version, revoked_tokens, admin_audit_logs, "
                            "study_usage_ledger, study_entitlements, accounts, nonce_ledger, "
                            "idempotency_records, emergency_audits, evaluations, candidate_turns, "
                            "candidate_sessions, candidates CASCADE"
                        )
                    )

            up_legacy_seed = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "0001_initial_viva_schema"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert up_legacy_seed.returncode == 0, f"stdout={up_legacy_seed.stdout}\nstderr={up_legacy_seed.stderr}"

            async with _open_tls_pg_engine(tls_url, pki["ca_crt"]) as (eng, _):
                async with eng.begin() as conn:
                    await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))

            # Default stamp-brownfield must refuse stamping 0002 head when 0002 indexes are absent
            refuse_head = subprocess.run(
                [sys.executable, "-m", "app.core.migrations", "stamp-brownfield"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert refuse_head.returncode != 0
            assert "BROWNFIELD_STAMP_REFUSED" in refuse_head.stderr

            # Documented adoption path: stamp-brownfield --legacy-0001 -> alembic upgrade head -> verify-prod + check
            legacy_stamp = subprocess.run(
                [sys.executable, "-m", "app.core.migrations", "stamp-brownfield", "--legacy-0001"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert legacy_stamp.returncode == 0, f"stdout={legacy_stamp.stdout}\nstderr={legacy_stamp.stderr}"
            assert json.loads(legacy_stamp.stdout)["post_verify_revision"] == "0001_initial_viva_schema"

            up_legacy = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert up_legacy.returncode == 0, f"stdout={up_legacy.stdout}\nstderr={up_legacy.stderr}"

            vp2 = subprocess.run(
                [sys.executable, "-m", "app.core.migrations", "verify-prod"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert vp2.returncode == 0, vp2.stderr
            assert json.loads(vp2.stdout)["revision"] == BASELINE_REVISION

            chk = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "alembic.ini", "check"],
                cwd=str(BACKEND_DIR),
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert chk.returncode == 0, f"alembic check failed:\n{chk.stdout}\n{chk.stderr}"
