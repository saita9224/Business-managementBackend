#!/usr/bin/env bash
# BizzMan daily PostgreSQL backup.
#
# Backs up the FULL database (covers public schema + all tenant schemas
# in one dump — required for django-tenants disaster recovery).
#
# Install on VPS:
#   mkdir -p ~/backups
#   cp deploy/vps/backup.sh ~/backups/backup.sh
#   chmod +x ~/backups/backup.sh
#
# Cron (daily at 02:00, keep 14 days):
#   0 2 * * * /home/collins/backups/backup.sh >> /home/collins/backups/backup.log 2>&1
#
# Credentials: reads DB_* vars from the app .env so no password is hardcoded.
# Adjust ENV_FILE path if your .env lives elsewhere.

set -euo pipefail

ENV_FILE="${ENV_FILE:-/home/collins/apps/Business-managementBackend/.env}"
BACKUP_DIR="${BACKUP_DIR:-/home/collins/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

# Load DB credentials from .env without sourcing the whole file
# (the .env may contain values unsafe to eval).
get_env() {
    grep -E "^$1=" "$ENV_FILE" | head -1 | cut -d= -f2- | tr -d '"'"'"' \r'
}

DB_NAME="$(get_env DB_NAME)"
DB_USER="$(get_env DB_USER)"
DB_HOST="$(get_env DB_HOST)"
DB_PORT="$(get_env DB_PORT)"
DB_PASSWORD="$(get_env DB_PASSWORD)"

DB_HOST="${DB_HOST:-localhost}"
DB_PORT="${DB_PORT:-5432}"

TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
OUTFILE="$BACKUP_DIR/bizzman_${TIMESTAMP}.dump"

mkdir -p "$BACKUP_DIR"

PGPASSWORD="$DB_PASSWORD" pg_dump \
    --host="$DB_HOST" \
    --port="$DB_PORT" \
    --username="$DB_USER" \
    --format=custom \
    --no-owner \
    --file="$OUTFILE" \
    "$DB_NAME"

# Compress-check the dump is readable
pg_restore --list "$OUTFILE" > /dev/null

echo "[$(date -Iseconds)] Backup OK: $OUTFILE ($(du -h "$OUTFILE" | cut -f1))"

# Retention: delete dumps older than RETENTION_DAYS
find "$BACKUP_DIR" -name 'bizzman_*.dump' -mtime "+$RETENTION_DAYS" -delete
