#!/bin/bash
# Puts a backup back on a new, empty server: server/restore.sh [smeltmark-….dump]
# Without a name it takes the newest. It never writes over a database that is in use.
source "$(dirname "$0")/lib.sh"
from=$(setting BACKUP_TO)
[ -n "$from" ] || { echo "Set BACKUP_TO in $ENV_FILE to where the backup is." >&2; exit 1; }
sql() { dc exec -T db psql -U postgres -d smeltmark -Atc "$1"; }

dc up -d --wait db
if [ "$(sql "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")" != 0 ]; then
  echo "This server's database isn't empty. Nothing was changed." >&2
  exit 1
fi
name=${1:-$(copy lsf --include 'smeltmark-*.dump' "$from/db" | sort | tail -1)}
[ -n "$name" ] || { echo "There is no backup in $from/db." >&2; exit 1; }

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
copy copy "$from/db/$name" /backups
copy copy "$from/files" /media
dc run --rm -T --entrypoint chown copy -R 10001 /media
dc exec -T db pg_restore -U postgres -d smeltmark --single-transaction --exit-on-error < "$BACKUP_DIR/$name"
echo "Restored $name. Now start everything: docker compose up -d --wait"
