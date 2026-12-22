#!/bin/bash
# Writes server/.env with fresh secrets: server/make-env.sh app.example.com
set -euo pipefail
cd "$(dirname "$0")"
file=${ENV_FILE:-.env}
[ $# = 1 ] || { echo "Give the web address, without https://"; exit 1; }
[ ! -e "$file" ] || { echo "$file is already there. Changing its secrets would lock you out."; exit 1; }
secret() { openssl rand -hex 32; }
umask 077
cat > "$file" <<END
SITE_ADDRESS=$1
DJANGO_SECRET_KEY=$(secret)
POSTGRES_PASSWORD=$(secret)
DB_ADMIN_PASSWORD=$(secret)

# Fill these in. Without email and the privacy contact, the server refuses to start.
EMAIL_HOST=
EMAIL_PORT=587
EMAIL_HOST_USER=
EMAIL_HOST_PASSWORD=
DEFAULT_FROM_EMAIL=
PRIVACY_CONTACT_NAME=
PRIVACY_CONTACT_EMAIL=

# Optional: reading bills with AI, and error alerts.
GEMINI_API_KEY=
SENTRY_DSN=

# Where backups go, as rclone writes it, such as backups:smeltmark. Without it they stay on this
# server and are lost with it. The second is an address to call after each good backup.
BACKUP_TO=
BACKUP_PING_URL=
END
echo "Wrote $file. Keep a copy of it somewhere safe: backups don't include it."
