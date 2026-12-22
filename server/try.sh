#!/bin/bash
# Tries the whole server on this computer: HTTPS, two companies, a backup, the loss of everything, and a
# restore. It uses throwaway secrets and its own volumes, sends nothing anywhere, and stops at the end.
set -euo pipefail
cd "$(dirname "$0")"
tmp=$(mktemp -d)
export COMPOSE_PROJECT_NAME=smeltmark-try ENV_FILE=$tmp/env BACKUP_DIR=$tmp/backups
export HTTP_PORT=18080 HTTPS_PORT=18443
site=https://localhost:18443
# The name is given here as well, because this removes volumes: never those of a real server.
dc() { docker compose -p smeltmark-try --env-file "$ENV_FILE" "$@"; }
finish() {
  code=$?
  [ $code = 0 ] || dc logs --tail 40 setup web worker caddy db || true
  dc --profile copy down --volumes --timeout 5 > /dev/null 2>&1 || true
  [ $code = 0 ] && echo "All good." || echo "FAILED. What it used is in $tmp"
}
trap finish EXIT
say() { echo "- $1"; }
fail() { echo "  $1" >&2; exit 1; }
same() { [ "$2" = "$3" ] || fail "$1: expected '$2', got '$3'"; }
get() { curl -ks -b "sessionid=$1" "${@:3}" "$site$2"; }
status() { get "$1" "$2" -o /dev/null -w '%{http_code}'; }
app() { dc exec -T web python manage.py shell -v0; }
sql() { dc exec -T db psql -U postgres -d smeltmark -Atc "$1"; }

./make-env.sh localhost > /dev/null
dc build -q

say "a server without email or a privacy contact refuses to start"
if dc up -d --wait > "$tmp/log" 2>&1; then fail "it started"; fi
dc logs setup > "$tmp/log"
grep -q core.E001 "$tmp/log" || fail "it stopped for another reason"
dc down --volumes > /dev/null 2>&1

sed -i.bak -e 's/^EMAIL_HOST=.*/EMAIL_HOST=mail.invalid/' -e 's/^PRIVACY_CONTACT_NAME=.*/PRIVACY_CONTACT_NAME=Try/' \
  -e 's/^PRIVACY_CONTACT_EMAIL=.*/PRIVACY_CONTACT_EMAIL=try@example.com/' \
  -e 's|^BACKUP_TO=.*|BACKUP_TO=/backups/elsewhere|' "$ENV_FILE"
dc up -d --wait > "$tmp/log" 2>&1 || { cat "$tmp/log"; exit 1; }

say "the site answers over HTTPS only, and only Caddy can be reached"
same health ok "$(curl -ks $site/health/)"
same "plain HTTP" https://localhost/ "$(curl -s -o /dev/null -w '%{redirect_url}' http://localhost:18080/)"
curl -ksD "$tmp/head" -o /dev/null $site/login/
grep -qi '^strict-transport-security: max-age=' "$tmp/head" || fail "no HSTS"
same "style sheet" 200 "$(curl -ks -o /dev/null -w '%{http_code}' $site/static/core/app.css)"
same "open ports" "18080 18443" "$(docker ps --filter label=com.docker.compose.project=smeltmark-try \
  --format '{{.Ports}}' | grep -oE ':[0-9]+->' | tr -d ':>-' | sort -u | xargs)"
same "admin login" /login/ "$(curl -ks -o /dev/null -w '%{redirect_url}' $site/admin/login/ | sed "s|$site||")"

say "it isn't root, and no secret or data is in the image"
same user 10001 "$(dc exec -T web id -u)"
same "files that don't belong" "" "$(dc exec -T web sh -c 'ls -d .git .env server/.env server/backups server/rclone media tests 2>/dev/null || true')"

say "two companies log in, and one adds a bill"
app > "$tmp/ids" <<'PY'
from importlib import import_module
from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from core.models import Membership, Organisation, User

for name in ("a", "b"):
    org = Organisation.objects.create(name=f"{name} Steel")
    user = User.objects.create_user(f"{name}@example.com")
    Membership.objects.create(user=user, organisation=org, role="owner")
    s = import_module(settings.SESSION_ENGINE).SessionStore()
    s[SESSION_KEY], s[HASH_SESSION_KEY] = str(user.pk), user.get_session_auth_hash()
    s[BACKEND_SESSION_KEY], s["org_id"] = settings.AUTHENTICATION_BACKENDS[0], str(org.id)
    s.create()
    print(s.session_key)

PY
a=$(sed -n 1p "$tmp/ids"); b=$(sed -n 2p "$tmp/ids")
dc exec -T web python -c "
import sys, weasyprint
sys.stdout.buffer.write(weasyprint.HTML(string='<p>Bill बिल').write_pdf())" > "$tmp/bill.pdf"
get "$a" /documents/ -c "$tmp/jar" > "$tmp/page"
token=$(sed -n 's/.*csrfmiddlewaretoken" value="\([^"]*\)".*/\1/p' "$tmp/page" | sed -n 1p)
csrf=$(awk '$6 == "csrftoken" {print $7}' "$tmp/jar")
same upload 302 "$(curl -ks -b "sessionid=$a; csrftoken=$csrf" -H "Origin: $site" -H "Referer: $site/documents/" \
  -F "csrfmiddlewaretoken=$token" -F kind=electricity_bill -F "files=@$tmp/bill.pdf" \
  -o /dev/null -w '%{http_code}' $site/documents/add/)"
get "$a" /documents/ > "$tmp/page"
doc=$(grep -oE '/documents/[0-9a-f-]{36}/' "$tmp/page" | sed -n 1p) || fail "the bill isn't listed"
sum() { get "$a" "${doc}file/" | openssl dgst -sha256 -r | cut -d' ' -f1; }
want=$(openssl dgst -sha256 -r "$tmp/bill.pdf" | cut -d' ' -f1)
same "the bill" "$want" "$(sum)"
same "a page of it" 200 "$(status "$a" "${doc}pages/1/")"
same "the other company" 404 "$(status "$b" "${doc}file/")"

say "the worker is listening"
dc exec -T worker celery -A config inspect ping -t 5 > "$tmp/log" 2>&1 || true
grep -q pong "$tmp/log" || fail "no answer"

say "a share link's address is in no log, even when the website is down"
status "" /share/SECRETLINK/ > /dev/null
dc stop web > /dev/null 2>&1
same "while it is down" 502 "$(status "" /share/SECRETLINK/)"
dc logs > "$tmp/log" 2>&1
grep -q '"status":502' "$tmp/log" || fail "Caddy didn't log the failure"
if grep -q SECRETLINK "$tmp/log"; then fail "found it"; fi
dc start web > /dev/null 2>&1

say "a backup, which can't be restored over a database in use"
mkdir -p "$BACKUP_DIR/elsewhere/db"
touch -t 202001010000 "$BACKUP_DIR/smeltmark-old.dump" "$BACKUP_DIR/elsewhere/db/smeltmark-old.dump"
./backup.sh > "$tmp/log" 2>&1 || { cat "$tmp/log"; exit 1; }
same "old backups" "" "$(find "$BACKUP_DIR" -name smeltmark-old.dump)"
tables="SELECT string_agg(t || (xpath('/row/n/text()', query_to_xml('SELECT count(*) AS n FROM ' || t, false, true, '')))[1]::text, ' ' ORDER BY t) FROM (SELECT tablename::text AS t FROM pg_tables WHERE schemaname = 'public') x"
before=$(sql "$tables")
[[ "$before" == *"capture_sourcedocument1"* ]] || fail "no rows were counted: $before"
if ./restore.sh > "$tmp/log" 2>&1; then fail "it was restored"; fi
grep -q "isn't empty" "$tmp/log" || fail "it stopped for another reason"

say "everything is lost, and restored from the backup"
dc --profile copy down --volumes --timeout 5 > /dev/null 2>&1
./restore.sh > "$tmp/log" 2>&1 || { cat "$tmp/log"; exit 1; }
same "rows in every table" "$before" "$(sql "$tables")"
dc up -d --wait > "$tmp/log" 2>&1 || { cat "$tmp/log"; exit 1; }
same "the bill" "$want" "$(sum)"
same "the other company" 404 "$(status "$b" "${doc}file/")"
app > "$tmp/out" <<'PY'
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from capture.models import SourceDocument
from core.models import AuditEvent, Organisation
from core.tenancy import tenant

print("rows without a company:", SourceDocument.objects.count(), AuditEvent.objects.count())
default_storage.save("try.txt", ContentFile(b"x"))
print("new files can be added")
with tenant(Organisation.objects.get(name="a Steel").id):
    try:
        print("the audit log was changed:", AuditEvent.objects.update(action="x"))
    except Exception as e:
        print("the audit log refused a change:", type(e).__name__)

PY
sed 's/^/  /' "$tmp/out"
grep -q 'company: 0 0' "$tmp/out" && grep -q 'can be added' "$tmp/out" && grep -q 'log refused' "$tmp/out" || fail "not as before"
