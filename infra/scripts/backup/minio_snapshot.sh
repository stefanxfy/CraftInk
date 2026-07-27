#!/usr/bin/env bash
# T157 / Phase 10: MinIO / S3 snapshot for CraftInk knowledge base.
#
# We use the ``mc mirror`` approach — pull every object from the
# live bucket into a date-stamped directory on a backup volume.
# This is the simplest approach that does NOT require server-side
# versioning (which MinIO supports via ``mc replicate`` but adds
# infra complexity beyond the MVP scope).
#
# Why not ``mc cp --recursive`` + delete? Because mirror preserves
# the source's deletion pattern: if a user deletes a material and
# the backup runs before the retention sweep, the next mirror will
# also delete the stale copy — which is exactly what we want for
# a "consistent point-in-time" backup semantics.
#
# Required env:
#   MINIO_ENDPOINT           e.g. http://localhost:9000
#   MINIO_ACCESS_KEY
#   MINIO_SECRET_KEY
#   MINIO_BUCKET             default: craftink
#   MINIO_ALIAS              default: craftink-prod
#   BACKUP_ROOT              default: ./backups/minio
#   RETENTION_DAYS           default: 30
set -euo pipefail

ENDPOINT="${MINIO_ENDPOINT:-http://localhost:9000}"
ACCESS_KEY="${MINIO_ACCESS_KEY:?MINIO_ACCESS_KEY is required}"
SECRET_KEY="${MINIO_SECRET_KEY:?MINIO_SECRET_KEY is required}"
BUCKET="${MINIO_BUCKET:-craftink}"
ALIAS="${MINIO_ALIAS:-craftink-prod}"
BACKUP_ROOT="${BACKUP_ROOT:-./backups/minio}"
RETENTION_DAYS="${RETENTION_DAYS:-30}"

stamp="$(date -u +%Y-%m-%dT%H%M%SZ)"
dest="$BACKUP_ROOT/${BUCKET}-${stamp}"

# Configure the alias. ``mc`` is shipped in the minio/mc image so
# this script is intended to run inside that container (or with mc
# installed locally).
echo "[minio_snapshot] $(date -u +%FT%TZ) configuring alias $ALIAS -> $ENDPOINT"
mc alias set "$ALIAS" "$ENDPOINT" "$ACCESS_KEY" "$SECRET_KEY"

# Health gate: bail if the cluster is unreachable so we don't make
# empty destination dirs that look like "successful" backups.
if ! mc ready "$ALIAS"; then
    echo "[minio_snapshot] FAIL: $ALIAS not ready" >&2
    exit 2
fi

mkdir -p "$dest"
echo "[minio_snapshot] mirroring $ALIAS/$BUCKET -> $dest"
mc mirror --overwrite --remove "$ALIAS/$BUCKET" "$dest" 2>>"$BACKUP_ROOT/mirror.log"

# Verify at least one object made it through. Empty backups are a
# common silent failure when IAM/credentials rotate.
object_count=$(mc ls --recursive "$dest" | wc -l | tr -d ' ')
if [[ "$object_count" -eq 0 ]]; then
    echo "[minio_snapshot] FAIL: zero objects in $dest — check credentials" >&2
    exit 3
fi

# Retention: tar+remove directories older than RETENTION_DAYS to
# reclaim space (each snapshot is a full mirror).
archived=0
while IFS= read -r -d '' old_dir; do
    echo "[minio_snapshot] archiving $old_dir -> $old_dir.tar.gz"
    tar -C "$BACKUP_ROOT" -czf "$old_dir.tar.gz" "$(basename "$old_dir")"
    rm -rf "$old_dir"
    archived=$((archived + 1))
done < <(find "$BACKUP_ROOT" -maxdepth 1 -type d -name "${BUCKET}-*" -mtime "+${RETENTION_DAYS}" -print0)

# Same for already-archived tars.
archived_tars=$(find "$BACKUP_ROOT" -name "${BUCKET}-*.tar.gz" -mtime "+${RETENTION_DAYS}" -print -delete | wc -l | tr -d ' ')

echo "[minio_snapshot] OK objects=$object_count archived=$archived tars_deleted=$archived_tars dest=$dest"