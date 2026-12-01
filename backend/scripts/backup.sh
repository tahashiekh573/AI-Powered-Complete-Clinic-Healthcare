#!/usr/bin/env bash
# PostgreSQL backup with retention. Schedule with cron, e.g.:
#   0 2 * * * /opt/tcms/backend/scripts/backup.sh >> /var/log/tcms-backup.log 2>&1
# Requires: pg_dump, DATABASE_URL in the environment (postgresql://user:pass@host:5432/db)
set -euo pipefail
BACKUP_DIR="${BACKUP_DIR:-./backups}"
RETENTION_DAYS="${RETENTION_DAYS:-30}"
URL="${DATABASE_URL/postgresql+psycopg/postgresql}"
mkdir -p "$BACKUP_DIR"
FILE="$BACKUP_DIR/tcms-$(date +%Y%m%d-%H%M%S).sql.gz"
pg_dump --no-owner --format=plain "$URL" | gzip > "$FILE"
echo "Backup written: $FILE"
find "$BACKUP_DIR" -name 'tcms-*.sql.gz' -mtime +"$RETENTION_DAYS" -delete
# Uploaded documents live in UPLOAD_DIR — back that directory up too (e.g. rsync / object storage).
