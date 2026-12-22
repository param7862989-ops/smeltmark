#!/bin/bash
# A copy of the database and of every file. Run it once a day (server/README.md).
source "$(dirname "$0")/lib.sh"
KEEP=14d
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
name=smeltmark-$(date -u +%Y%m%dT%H%M%SZ).dump

# The database first. Files are only ever added, so every file it names is still there afterwards.
# As the admin user: the app's own role can't see every company's rows.
dc exec -T db pg_dump -U postgres --format=custom smeltmark > "$BACKUP_DIR/unfinished"
dc exec -T db pg_restore --list < "$BACKUP_DIR/unfinished" > /dev/null  # it can be read back
mv "$BACKUP_DIR/unfinished" "$BACKUP_DIR/$name"
copy delete --min-age $KEEP --include 'smeltmark-*.dump' /backups

to=$(setting BACKUP_TO)
if [ -z "$to" ]; then
  echo "$name is only on this server, without the uploaded files. Set BACKUP_TO in $ENV_FILE." >&2
  exit 1
fi
copy copy "/backups/$name" "$to/db"
copy copy --immutable /media "$to/files"
copy delete --min-age $KEEP --include 'smeltmark-*.dump' "$to/db"
ping=$(setting BACKUP_PING_URL)
[ -z "$ping" ] || curl -fsS --retry 3 -o /dev/null "$ping"
echo "$name and the files are in $to"
