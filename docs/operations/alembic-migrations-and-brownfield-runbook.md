# Operator Runbook — PostgreSQL Alembic Migrations & Brownfield Adoption (#1E-C / #1E-D)

**Status:** Stage 3.2-B.4.20 RC (`#1E-C` + `#1E-D`)  
**Scope:** Primary PostgreSQL transactional/viva schema (7 ORM tables) managed via `alembic==1.20.1`, current Alembic head `0002_retention_purge` (extending baseline `0001_initial_viva_schema`).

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
     - `alembic_version` exists, contains a single row, and matches the application Alembic head (`0002_retention_purge`), AND
     - Exact schema parity holds across `current_schema()`: only the 7 managed tables plus `alembic_version` are permitted (no unexpected tables, no unexpected extra columns, no unexpected server defaults, and no unexpected FKs, unique constraints, CHECK constraints, or non-constraint-backing indexes), and every column, type, nullability, default (`idle_ttl_sec DEFAULT 900`), PK, FK (`ON DELETE CASCADE`/`SET NULL`), unique constraint name (including `evaluations_turn_id_key`), valid CHECK constraint semantics, and index (including valid, non-partial, non-expression btree `0002` retention indexes) matches the head contract.

---

## 2. Greenfield Deployment & `0001 -> 0002` Upgrade

### 2.1 New Empty PostgreSQL Database
Run migrations **before** starting Uvicorn in production. Credentials must come from environment variables (`alembic.ini` stores no URL or secrets):

```bash
cd backend
ENVIRONMENT=production \
DATABASE_URL="postgresql://USER:PASSWORD@HOST:5432/DBNAME" \
DB_SSL_MODE=verify-full \
DB_SSL_ROOT_CERT=/path/to/ca-bundle.pem \
alembic -c alembic.ini upgrade head
```

### 2.2 Populated `0001_initial_viva_schema` -> `0002_retention_purge` Upgrade
For an existing Alembic-managed database at `0001_initial_viva_schema` containing live rows:

```bash
cd backend
ENVIRONMENT=production \
DATABASE_URL="postgresql://USER:PASSWORD@HOST:5432/DBNAME" \
DB_SSL_MODE=verify-full \
DB_SSL_ROOT_CERT=/path/to/ca-bundle.pem \
alembic -c alembic.ini upgrade head
```

`0002_retention_purge` creates only the three retention indexes (`ix_candidate_sessions_expires_at`, `ix_candidate_sessions_created_at`, `ix_idempotency_records_lease_expires_at`) without touching existing rows.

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

### Case A — Pre-Existing Schema Already Matching Head (`0002_retention_purge`, Including All 3 Retention Indexes)

1. Read-only verification (`python -m app.core.migrations verify-brownfield`) — fails closed with `BROWNFIELD_STAMP_REFUSED` if any table, column, default, constraint, or index is missing/partial/invalid/unexpected, or if `alembic_version` holds a conflicting revision.
2. Verified stamp (`python -m app.core.migrations stamp-brownfield`) — stamps `0002_retention_purge` ONLY upon 100% invariant parity and re-runs `verify-prod` post-stamp.

### Case B — Unversioned Legacy `0001` Schema (Missing the 3 `0002` Retention Indexes)

Default `verify-brownfield` / `stamp-brownfield` refuses to stamp `0002_retention_purge` when the `0002` indexes do not yet exist. Adopt an unversioned `0001` schema through the explicit two-step path:

```bash
cd backend
# 1. Verify exact 0001 baseline parity (read-only) and stamp 0001_initial_viva_schema
ENVIRONMENT=production \
DATABASE_URL="postgresql://USER:PASSWORD@HOST:5432/DBNAME" \
DB_SSL_MODE=verify-full \
DB_SSL_ROOT_CERT=/path/to/ca-bundle.pem \
python -m app.core.migrations stamp-brownfield --legacy-0001

# 2. Apply 0002_retention_purge via Alembic to create the 3 verified retention indexes
ENVIRONMENT=production \
DATABASE_URL="postgresql://USER:PASSWORD@HOST:5432/DBNAME" \
DB_SSL_MODE=verify-full \
DB_SSL_ROOT_CERT=/path/to/ca-bundle.pem \
alembic -c alembic.ini upgrade head

# 3. Confirm exact head parity
ENVIRONMENT=production \
DATABASE_URL="postgresql://USER:PASSWORD@HOST:5432/DBNAME" \
DB_SSL_MODE=verify-full \
DB_SSL_ROOT_CERT=/path/to/ca-bundle.pem \
python -m app.core.migrations verify-prod
```

---

## 4. Rollback Policy (Critical Warning)

- **`alembic downgrade base` IS DESTRUCTIVE:** In the baseline revision `0001_initial_viva_schema`, `downgrade()` executes `DROP TABLE` across all seven application tables (`nonce_ledger`, `idempotency_records`, `emergency_audits`, `evaluations`, `candidate_turns`, `candidate_sessions`, `candidates`). Downgrading only from `0002_retention_purge` to `0001_initial_viva_schema` drops only the three `0002` indexes.
- **Disposables Only:** `downgrade base` is permitted ONLY on disposable CI/test databases for schema round-trip verification.
- **Persistent / Production Recovery:** NEVER use `alembic downgrade base` to recover a persistent or production database. Persistent rollback MUST use an operator-verified backup/restore procedure (governed under `#1E-D` in [retention-backup-restore-runbook.md](./retention-backup-restore-runbook.md)).
