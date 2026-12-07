# Operator Runbook — Bounded Retention Purge & Disposable Backup/Restore Verification (#1E-D)

**Status:** Stage 3.2-B.4.20 RC (`#1E-D`)  
**Scope:** Application-session/idempotency retention behavior and an operator-invoked PostgreSQL backup/restore verification against **disposable databases only**.  
**Not in scope:** Production promotion, production backup scheduling, point-in-time recovery, clinical-audit retention approval, and any purge of `emergency_audits`.

---

## 1. Approved RC Retention Rules

These rules preserve the pre-existing 30-day session semantics and add an explicit idempotency grace period. They are engineering behavior for the RC; they are not a production privacy guarantee or a service-level commitment.

| Data | Eligibility for automatic deletion | Preservation rule |
|---|---|---|
| `candidate_sessions` (and cascading turns/evaluations) | `expires_at <= now` **or** `created_at <= now - 30 days` | Active sessions are retained. Deletion uses the existing candidate-scoped conditional delete and `emergency_audits.session_id` is set to `NULL`, not deleted. |
| `candidate_turns` / `evaluations` | Deleted only through their parent session's existing cascade/defensive cleanup | No independent age-based turn/evaluation purge exists. |
| `idempotency_records` | `lease_expires_at <= now - 30 days` | Records whose lease has not yet expired, or expired less than 30 days ago, are retained. Both `COMPLETED` and `CLAIMED` records follow the same lease-based rule. |
| Orphaned `candidates` | **Never auto-purged** | Retained; no automatic candidate garbage collection. |
| `emergency_audits` | **Never auto-purged** | Separate from session PII retention. No clinical-audit retention period is assigned here. |
| Expired `nonce_ledger` rows | Existing cleanup (`expires_at` elapsed) | Unchanged; cleaned in the same final transaction as the session purge run. |

The 30-day values are intentional RC constants: `retention_days=30` for sessions and `IDEMPOTENCY_RECORD_RETENTION_GRACE_DAYS=30` for idempotency records. Do not shorten either value without a separately approved policy.

---

## 2. Runtime Behavior and Safety Limits

- **Worker cadence:** `retention_purge_worker_loop` runs every `RETENTION_PURGE_INTERVAL_SEC` seconds (default `3600`) while the application is running. It is not an external cron job and does not run when the process is stopped.
- **Bounded batches:** each cleanup processes at most `batch_size=100` rows at a time and accepts `1..500`. Each batch is committed independently, so a later failure does not roll back earlier committed work.
- **PostgreSQL concurrency:** batch claims use `FOR UPDATE SKIP LOCKED`. Two workers therefore skip each other's in-flight rows instead of blocking. Deleting a claimed row still goes through the existing candidate-scoped conditional delete.
- **B1 timeout budget:** PostgreSQL sessions run with `statement_timeout=10000 ms` and `lock_timeout=5000 ms`. Batch size is intentionally small so a single batch stays well inside that budget; a timeout fails that batch only.
- **Failure behavior:** any batch failure rolls back the current batch and aborts that worker run. The next scheduled interval retries. Earlier committed batches remain deleted. A defensive guard aborts the run if a batch selects rows but deletes none, preventing an infinite loop.
- **SQLite/non-production:** the same functions run without `SKIP LOCKED`; batch commits and eligibility rules are identical. SQLite sidecars (`viva_auth_sessions.db`, `viva_idempotency.db`) remain outside Alembic and outside these retention helpers.

---

## 3. Index Justification (PostgreSQL 16.2 `EXPLAIN`)

The migration `0002_retention_purge` adds exactly three indexes. Each index was measured on disposable PostgreSQL 16.2 databases using 200,000 synthetic rows. The measurements are engineering evidence for index selection, not production capacity claims.

Fixture shape:

- `candidate_sessions`: 200,000 rows; 20 already expired by `expires_at`; 4,000 older than 30 days by `created_at` with a future `expires_at`; 195,980 otherwise active. The `expires_at` query excludes the 20 expired IDs before testing the age fallback, matching the implemented query shape.
- `idempotency_records`: 200,000 rows; 2,000 stale rows beyond the 30-day lease grace and 198,000 non-eligible rows.
- Statements used `LIMIT` batch sizes and `FOR UPDATE SKIP LOCKED`-compatible shapes, and were compared with and without the candidate index.

| Index | Query | Without index | With index | Decision |
|---|---|---|---|---|
| `ix_candidate_sessions_expires_at` | expired-session batch ordered by `expires_at, id` | 52.49 ms (`Seq Scan` + `Sort`, 199,980 rows removed by filter) | 0.107 ms (`Index Scan` + `Incremental Sort`) | **Keep** — decisive improvement and directly serves the primary expiry rule. |
| `ix_idempotency_records_lease_expires_at` | stale idempotency batch ordered by `lease_expires_at, id` | 48.35 ms (`Seq Scan` + `Sort`, 198,000 rows removed by filter) | 5.60 ms (`Index Scan` + `Incremental Sort`) | **Keep** — roughly 8.6× faster and directly serves the grace-period rule. |
| `ix_candidate_sessions_created_at` | age-fallback batch ordered by `created_at, id` | 43.05 ms (`Seq Scan` + `Sort`, 196,000 rows removed by filter) | 28.39 ms (`Index Scan` + `Incremental Sort`) | **Keep, re-evaluate under production volume** — the gain is modest (~34%) and applies only to the age fallback. Plan shape demonstrably changes from full scan + sort to index scan + incremental sort. |

Rerun this comparison on any material change to the eligibility predicates, batch ordering, or expected row distribution before adding or removing a retention index. Do not add an index without a measured plan comparison.

Raw `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` output for these comparisons is retained in [`evidence/pg16-retention-index-explain.json`](./evidence/pg16-retention-index-explain.json) (SHA-256 `81da8811dbaea1802618118efba74d18d4da70725c45051009f17ccaca3e59d5`).

---

## 4. Disposable Backup/Restore Verification

`backend/scripts/verify_postgres_backup_restore.py` is an operator-invoked verification tool. It is **not** a backup scheduler and must not be pointed at production or any database that retains data you care about.

### 4.1 Safety gates (all must pass; otherwise the script exits non-zero)

1. **Disposable identity:** both source and restore databases must have names beginning with `disposable_` **and** a database comment exactly equal to `DISPOSABLE_BACKUP_RESTORE_TEST:<run-id>`.
2. **Public schema only & database-wide empty target:** the managed application schema must be `public` with zero extra non-public schemas; `pg_dump` and `pg_restore` are scoped with `--schema=public`; and the restore target must have zero non-system relations across all non-system schemas both at preflight and on an **immediate recheck right before `pg_restore`**.
3. **Frozen single-TCP endpoint (no post-preflight redirection):** the service file is parsed once at startup into an immutable single-host/single-port TCP endpoint for each database. Routing/auth overrides in the service file or inherited environment (`hostaddr`/`PGHOSTADDR`, `target_session_attrs`/`PGTARGETSESSIONATTRS`, `load_balance_hosts`/`PGLOADBALANCEHOSTS`, `service`/`PGSERVICE`, `servicefile`/`PGSERVICEFILE`, `channel_binding`/`PGCHANNELBINDING`, `sslnegotiation`/`PGSSLNEGOTIATION`, comma-separated hosts/ports, Unix sockets) are rejected; `STRIPPED_CLIENT_ENV_VARS` (`PGHOSTADDR`, `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `PGSERVICE`, `PGSERVICEFILE`, etc.) are stripped from child client environments so edits to the service file or inherited env vars cannot redirect clients; and all `psql`, `pg_dump`, `pg_restore`, and SQLAlchemy connections target the exact same frozen endpoint.
4. **Distinct databases:** source and restore must resolve to different `(host, port, dbname)` endpoints.
5. **TLS & no GSS downgrade:** `PGSSLMODE=verify-full`, explicit `sslmode=verify-full` + matching `sslrootcert` in each service section, and `gssencmode=disable` (`PGGSSENCMODE=disable`) are enforced via explicit connection options on every `psql`, `pg_dump`, `pg_restore`, and SQLAlchemy invocation, and live `pg_stat_ssl.ssl = true` is verified during the `psql` identity and pre-restore probes.
6. **Artifacts:** verification artifacts must be created beneath `/tmp`, and private client logs are written with `0600` permissions.
7. **Encryption:** uploads are refused unless an encryption wrapper is configured. Storage upload and download wrappers must be supplied together. A downloaded artifact must match the uploaded artifact's SHA-256 before restore.
8. **Predicate safety:** credentials come from libpq service files and environment variables; the tool never embeds or prints DSNs or credentials. Failures print only a safe reason or exception type.

The script refuses with exit code `2` for a refused/disposable-gate failure and exit code `1` for an unexpected execution failure.

### 4.2 Prepare disposable databases

Create two empty disposable databases on a **disposable** PostgreSQL instance, migrate the source, and mark both. Example (run as an administrator on the disposable cluster):

```sql
CREATE DATABASE disposable_retention_source;
CREATE DATABASE disposable_retention_restore;
COMMENT ON DATABASE disposable_retention_source IS 'DISPOSABLE_BACKUP_RESTORE_TEST:rc-drill-20261205';
COMMENT ON DATABASE disposable_retention_restore IS 'DISPOSABLE_BACKUP_RESTORE_TEST:rc-drill-20261205';
```

Migrate and (optionally) seed the source database with synthetic rows:

```bash
cd backend
ENVIRONMENT=production \
DATABASE_URL="postgresql://USER:PASSWORD@DISPOSABLE_HOST:5432/disposable_retention_source" \
DB_SSL_MODE=verify-full \
DB_SSL_ROOT_CERT=/path/to/ca.pem \
alembic -c alembic.ini upgrade head
```

The restore database must remain empty (no Alembic run, no tables).

### 4.3 Supply a libpq service file

```ini
[source]
host=DISPOSABLE_HOST
port=5432
dbname=disposable_retention_source
user=USER
sslmode=verify-full
sslrootcert=/path/to/ca.pem

[restore]
host=DISPOSABLE_HOST
port=5432
dbname=disposable_retention_restore
user=USER
sslmode=verify-full
sslrootcert=/path/to/ca.pem
```

Keep this file outside the repository and readable only by the operator. Supply the password through a protected mechanism such as `PGPASSWORD` or a `.pgpass` file; do not commit it.

### 4.4 Wrapper contract

Wrappers are absolute executable paths. They receive arguments exactly as follows and must exit non-zero on failure:

| Option | Invocation | Requirement |
|---|---|---|
| `--encryptor` | `ENCRYPTOR <plaintext-dump> <encrypted-output>` | Must create a non-empty encrypted artifact. |
| `--decryptor` | `DECRYPTOR <encrypted-input> <plaintext-output>` | Must reproduce bytes whose SHA-256 matches the original dump. |
| `--storage-upload-wrapper` | `UPLOAD <encrypted-artifact>` | Must leave the artifact available for the download wrapper. |
| `--storage-download-wrapper` | `DOWNLOAD <destination>` | Must create a non-empty copy with the same SHA-256 as the uploaded artifact. |

The tool never parses provider-specific storage APIs; operators adapt these wrappers to their backup store.

### 4.5 Run the verification

```bash
cd backend
ENVIRONMENT=production \
PGSSLMODE=verify-full \
PGSSLROOTCERT=/path/to/ca.pem \
PGPASSWORD='***' \
python scripts/verify_postgres_backup_restore.py \
  --pg-service-file /path/to/disposable.service.conf \
  --source-service source \
  --restore-service restore \
  --ca-cert /path/to/ca.pem \
  --run-id rc-drill-20261205 \
  --artifact-dir /tmp \
  --pg-bin-dir /usr/lib/postgresql/16/bin \
  --encryptor /path/to/encrypt.sh \
  --decryptor /path/to/decrypt.sh \
  --storage-upload-wrapper /path/to/upload.sh \
  --storage-download-wrapper /path/to/download.sh
```

The command emits a JSON report on stdout. A passing run contains at least:

- `"status": "verified"` and `"tls_mode": "verify-full"`;
- matching `source_revision` and `restore_revision` equal to `0002_retention_purge`;
- identical `table_row_counts` for the seven application tables;
- all-zero `integrity_counts` (FK orphans, invalid `idle_ttl_sec`, out-of-range evaluation scores);
- `logical_dump_sha256` and `encrypted_artifact_sha256`;
- `"artifact_disposition": "temporary files removed after process completion"`.

A restore-drill record should retain the report plus the operator's date, PostgreSQL version, migration revision, and wrapper identification. Do not retain plaintext dumps or credentials.

### 4.6 What this verification does and does not prove

**Proves:** a logical dump of the disposable source can be encrypted, uploaded, downloaded byte-identically, decrypted, restored into an empty disposable database, migrated to the expected revision, and reconciled to the same table counts with no FK/CHECK integrity violations.

**Does not prove:** production backup scheduling, retention of backups, provider-side durability, PITR, encryption-key management, audit-log retention, RPO/RTO, or authorization to operate in production. A green verification run is not a production promotion gate.

### 4.7 Failure handling

- A refused marker or non-empty target is expected behavior; fix the target, do not bypass the gate.
- A checksum mismatch means the storage path or encryption wrapper altered bytes; investigate before restoring.
- A restore failure leaves the disposable target partially populated in some cases; discard and recreate the disposable database rather than reusing it.
- Never re-run the tool against a database that has lost its disposable marker or contains non-synthetic data.

---

## 5. Verification Evidence in the Repository

- `backend/tests/test_stage_3_2_retention_purge.py` — SQLite batching, partial-commit failure isolation, and 30-day idempotency grace/boundary behavior.
- `backend/tests/integration/test_package_6_postgres_live.py` — live PostgreSQL backup/retention behavior including `SKIP LOCKED` skipping a row locked by another transaction, batch limits, and idempotency grace preservation.
- `backend/tests/test_stage_3_2_backup_restore_safety.py` — refusal gates for unmarked/non-disposable databases and non-`public` schemas.
- `backend/alembic/versions/0002_bounded_retention_purge_indexes.py` — the three indexes above; `downgrade()` drops only those indexes.
- `backend/app/core/migrations.py` — expected-schema contract updated to the `0002_retention_purge` head and index list; production startup remains fail-closed on drift.

The end-to-end disposable TLS smoke run used ephemeral certificates and confirmed: migration to `0002_retention_purge`, encrypted upload/download checksum equality, restore into an empty database, zero integrity violations, and refusal of a non-marked `postgres` database.
