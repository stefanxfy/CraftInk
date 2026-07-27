#!/usr/bin/env bash
# T157 / Phase 10: PostgreSQL logical backup (pg_dump) for CraftInk.
#
# Outputs a timestamped, gzip-compressed custom-format dump into the
# directory specified by ``$BACKUP_DIR`` (default ``./backups/pg``).
# We deliberately use ``--format=custom`` (pg_restore-compatible) so
# we can do parallel restore on a fresh cluster via ``pg_restore -j``.
#
# Required env:
#   POSTGRES_HOST      default: localhost
#   POSTGRES_PORT      default: 5432
#   POSTGRES_USER      default: postgres
#   POSTGRES_DB        default: craftink
#   PGPASSWORD         (read from env or .pgpass)
#   BACKUP_DIR         default: ./backups/pg
#   RETENTION_DAYS     default: 14
#
# Cron suggestion (daily 03:30 server-local):
#   30 3 * * * /opt/craftink/infra/scripts/backup/pg_dump.sh >> /var/log/craftink/backup.log 2>&1
#
# Restore (full):
#   pg_restore --create --clean --if-exists -d postgres \\
#       backups/pg/craftink-2026-07-20T033001.dump
set -euo pipefail

HOST="${POSTGRES_HOST:-localhost}"
PORT="${POSTGRES_PORT:-5432}"
USER="${POSTGRES_USER:-postgres}"
DB="${POSTGRES_DB:-craftink}"
BACKUP_DIR="${BACKUP_DIR:-./backups/pg}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

mkdir -p "$BACKUP_DIR"

stamp="$(date -u +%Y-%m-%dT%H%M%SZ)"
out="$BACKUP_DIR/${DB}-${stamp}.dump"

echo "[pg_dump] $(date -u +%FT%TZ) starting -> $out"
pg_dump \
    --host="$HOST" \
    --port="$PORT" \
    --username="$USER" \
    --dbname="$DB" \
    --format=custom \
    --compress=6 \
    --no-owner \
    --no-privileges \
    --verbose \
    --file="$out" 2>>"$BACKUP_DIR/pg_dump.log"

# Sanity-check the dump — pg_restore --list exits 0 even on
# unparseable files, so we grep the table list for at least one
# known-good table.
echo "[pg_dump] verifying $out"
if ! pg_restore --list "$out" | grep -q "TABLE.*writing_styles"; then
    echo "[pg_dump] FAIL: writing_styles table missing in dump" >&2
    exit 2
fi

# Apply retention policy: delete anything older than RETENTION_DAYS.
deleted=$(find "$BACKUP_DIR" -name "${DB}-*.dump" -mtime "+${RETENTION_DAYS}" -print -delete | wc -l | tr -d ' ')
echo "[pg_dump] retention: removed $deleted file(s) older than ${RETENTION_DAYS}d"

size=$(stat -c%s "$out" 2>/dev/null || stat -f%z "$out")
echo "[pg_dump] OK size=${size}B file=$out"