# Operator Runbook — PostgreSQL Alembic Migrations & Brownfield Adoption (#1E-C)

**Status:** Stage 3.2-B.4.20 RC (`#1E-C`)  
**Scope:** Primary PostgreSQL transactional/viva schema (7 ORM tables) managed via `alembic==1.20.1`.

---

## 1. Scope Boundaries

1. **Managed PostgreSQL Schema (7 tables):**
   - `candidates`
   - `candidate_sessions`
   - `candidate_turns`
   - `evaluations`
   - `emergency_audits`
   - `idempotency_records`
   - `nonce_ledger`
   - Plus Alembic's version metadata table `alembic_version`.
2. **Strictly Excluded Sidecars:**
   - Legacy Phase 3 SQLite sidecar stores (`backend/viva_auth_sessions.db`, `backend/viva_idempotency.db` and their `-wal`/`-shm` files) remain outside Alembic scope and MUST NOT be merged into the PostgreSQL migration history.
3. **Zero Silent DDL in Production:**
   - Production startup (`ENVIRONMENT=production`) NEVER runs `Base.metadata.create_all` or `ALTER TABLE` (`ensure_schema_upgrades`).
   - Instead, `lifespan()` -> `init_db()` -> `verify_production_schema()` connects read-only via verified `verify-full` TLS + B1 timeouts and **fails closed** unless:
     - `alembic_version` exists, contains a single row, and matches the application Alembic head (`0001_initial_viva_schema`), AND
     - Exact schema parity holds across `current_schema()`: only the 7 managed tables plus `alembic_version` are permitted (no unexpected tables, no unexpected extra columns, no unexpected server defaults, and no unexpected FKs, unique constraints, CHECK constraints, or non-constraint-backing indexes), and every column, type, nullability, default (`idle_ttl_sec DEFAULT 900`), PK, FK (`ON DELETE CASCADE`/`SET NULL`), unique constraint name (including `evaluations_turn_id_key`), valid CHECK constraint semantics, and index matches the baseline contract.

---

## 2. Greenfield Deployment (New Empty PostgreSQL Database)

Run migrations **before** starting Uvicorn in production. Credentials must come from environment variables (`alembic.ini` stores no URL or secrets):

```bash
cd backend
ENVIRONMENT=production \
DATABASE_URL="postgresql://USER:PASSWORD@HOST:5432/DBNAME" \
DB_SSL_MODE=verify-full \
DB_SSL_ROOT_CERT=/path/to/ca-bundle.pem \
alembic -c alembic.ini upgrade head
```

Optionally verify read-only startup readiness before launching the server:

```bash
ENVIRONMENT=production \
DATABASE_URL="postgresql://USER:PASSWORD@HOST:5432/DBNAME" \
DB_SSL_MODE=verify-full \
DB_SSL_ROOT_CERT=/path/to/ca-bundle.pem \
python -m app.core.migrations verify-prod
```

---

## 3. Conservative Brownfield Adoption (Pre-Existing 7-Table Database Without `alembic_version`)

For an existing PostgreSQL database previously initialized via `Base.metadata.create_all` + `ensure_schema_upgrades`, **do NOT blindly run `alembic stamp head`**. Always use the read-only invariant gate first:

### Step 1 — Read-Only Brownfield Verification (Zero Mutations)

```bash
cd backend
ENVIRONMENT=production \
DATABASE_URL="postgresql://USER:PASSWORD@HOST:5432/DBNAME" \
DB_SSL_MODE=verify-full \
DB_SSL_ROOT_CERT=/path/to/ca-bundle.pem \
python -m app.core.migrations verify-brownfield
```

- Exits non-zero with `BROWNFIELD_STAMP_REFUSED` if any table, column, `NOT NULL`, `DEFAULT 900`, FK `ON DELETE`, unique constraint (`evaluations_turn_id_key`, etc.), `CHECK` expression/validation (`CONVALIDATED`), or index is missing/drifted, or if `alembic_version` holds a non-head revision.

### Step 2 — Verified Brownfield Stamp

```bash
cd backend
ENVIRONMENT=production \
DATABASE_URL="postgresql://USER:PASSWORD@HOST:5432/DBNAME" \
DB_SSL_MODE=verify-full \
DB_SSL_ROOT_CERT=/path/to/ca-bundle.pem \
python -m app.core.migrations stamp-brownfield
```

- Runs `verify-brownfield` first, stamps `0001_initial_viva_schema` ONLY upon 100% invariant parity, leaves the database completely untouched on failure, and re-runs `verify-prod` post-stamp.

---

## 4. Rollback Policy (Critical Warning)

- **`alembic downgrade base` IS DESTRUCTIVE:** In the baseline revision `0001_initial_viva_schema`, `downgrade()` executes `DROP TABLE` across all seven application tables (`nonce_ledger`, `idempotency_records`, `emergency_audits`, `evaluations`, `candidate_turns`, `candidate_sessions`, `candidates`).
- **Disposables Only:** `downgrade base` is permitted ONLY on disposable CI/test databases for schema round-trip verification.
- **Persistent / Production Recovery:** NEVER use `alembic downgrade base` to recover a persistent or production database. Persistent rollback MUST use an operator-verified backup/restore procedure (governed under `#1E-D`).
