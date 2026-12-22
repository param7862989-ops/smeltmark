# Shared by backup.sh and restore.sh.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
export ENV_FILE=${ENV_FILE:-.env} BACKUP_DIR=${BACKUP_DIR:-./backups}
dc() { docker compose --env-file "$ENV_FILE" "$@"; }
setting() { sed -n "s/^$1=//p" "$ENV_FILE"; }
copy() { dc run --rm -T copy "$@"; }  # rclone, which sees only the files and the backup folder
