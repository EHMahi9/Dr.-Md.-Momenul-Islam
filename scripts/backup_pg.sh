#!/usr/bin/env bash
set -euo pipefail

# Automated PostgreSQL backup & verification script for drmomenul-pg.
# Usage:
#   ./scripts/backup_pg.sh [--verify-restore]
#   BACKUP_DIR=/path/to/backups ./scripts/backup_pg.sh

CONTAINER_NAME="${PG_CONTAINER_NAME:-drmomenul-pg}"
DB_NAME="${PG_DB_NAME:-drmomenul_db}"
DB_USER="${PG_DB_USER:-drmomenul_user}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/.drmomenul/backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-7}"

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="$BACKUP_DIR/drmomenul_pg_${STAMP}.sql.gz"
TMP_FILE="${OUT_FILE}.tmp"

echo "[backup_pg] Dumping $DB_NAME from container $CONTAINER_NAME..."
docker exec "$CONTAINER_NAME" pg_dump -U "$DB_USER" -d "$DB_NAME" --no-owner --no-privileges \
  | gzip -9 > "$TMP_FILE"
mv "$TMP_FILE" "$OUT_FILE"
chmod 600 "$OUT_FILE"

SIZE_BYTES="$(stat -c%s "$OUT_FILE")"
echo "[backup_pg] Created $OUT_FILE ($SIZE_BYTES bytes)."

# Verify gzip stream integrity cleanly
gzip -t "$OUT_FILE"
echo "[backup_pg] Gzip integrity verified."

# Optional non-destructive restore drill into an ephemeral scratch database inside drmomenul-pg
if [[ "${1:-}" == "--verify-restore" ]]; then
  DRILL_DB="drmomenul_restore_drill_${STAMP,,}"
  echo "[backup_pg] Running restore drill into scratch DB $DRILL_DB..."
  docker exec "$CONTAINER_NAME" psql -U "$DB_USER" -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE \"$DRILL_DB\";"
  trap 'docker exec "$CONTAINER_NAME" psql -U "$DB_USER" -d postgres -c "DROP DATABASE IF EXISTS \"$DRILL_DB\";" >/dev/null 2>&1 || true' EXIT
  gunzip -c "$OUT_FILE" | docker exec -i "$CONTAINER_NAME" psql -U "$DB_USER" -d "$DRILL_DB" -v ON_ERROR_STOP=1 >/dev/null
  echo "[backup_pg] Restore drill succeeded cleanly in $DRILL_DB."
fi

# Prune backups older than RETENTION_DAYS
find "$BACKUP_DIR" -maxdepth 1 -type f -name 'drmomenul_pg_*.sql.gz' -mtime +"$RETENTION_DAYS" -delete
