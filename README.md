# Smeltmark

Verifier-ready CBAM emissions data for small Indian steel and aluminium exporters.
Upload bills and production logs, confirm the numbers, and get the emissions pack your
EU buyer and verifier need.

```bash
brew install pango
uv sync
docker compose up -d
uv run pytest -q
```

To run it: copy `.env.example` to `.env`, then in two terminals

```bash
set -a; source .env; set +a
uv run python manage.py migrate
uv run python manage.py runserver
```

```bash
set -a; source .env; set +a
uv run celery -A config worker -l info
```

`pango` draws the PDF reports. On Linux, install `libpango-1.0-0`, `libpangoft2-1.0-0` and
`libharfbuzz-subset0` instead.

The second one reads bills with AI and needs `GEMINI_API_KEY`. Without it, numbers are typed in.

To be told when something breaks, set `SENTRY_DSN` in `.env` to the address of a Sentry project. Alerts say
which part of the code failed and never whose data it was (`config/alerts.py`); the full error is in the
server's log. Point an uptime checker at `/health/`: it answers `ok` while the website and its database work.

A person who asks to be removed (DPDP Act 2023, section 12(3)) is removed with
`uv run python manage.py anonymise them@example.com`. It shows what it would change and what has to be
kept; add `--confirm` to do it. Set `PRIVACY_CONTACT_NAME` and `PRIVACY_CONTACT_EMAIL` in `.env` for the
privacy page.

Login codes and share link codes are printed in the server's console until email is set up.
To send them with Amazon SES in Mumbai (`ap-south-1`):

1. In the SES console, verify the domain the email comes from, with its DKIM records.
2. Ask AWS for production access. Until then SES only delivers to addresses you have verified.
3. Make SMTP credentials in SES. They are not your AWS access key.
4. In `.env`, set `EMAIL_HOST=email-smtp.ap-south-1.amazonaws.com`, `EMAIL_HOST_USER`,
   `EMAIL_HOST_PASSWORD`, and `DEFAULT_FROM_EMAIL` to an address on the verified domain.
5. Check it with `uv run python manage.py sendtestemail you@example.com`.

Uploads and the PDFs made here are kept in `MEDIA_ROOT` on the server's disk until
`AWS_STORAGE_BUCKET_NAME` is set. To keep them in Amazon S3 instead:

1. Make a bucket in Asia Pacific (Mumbai), `ap-south-1`. Leave "Block all public access" on, and turn
   on Bucket Versioning, so a file can't be lost by mistake.
2. Give the server access to that bucket only: an IAM role on the server, or keys in
   `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`.
3. Set `AWS_STORAGE_BUCKET_NAME` in `.env`.

Files already on disk aren't moved; copy them into the bucket with the same names first.

`capture/data/eu-operator-emissions-report-v1.0.xlsx` is the European Commission's
[operator's emissions report template](https://taxation-customs.ec.europa.eu/carbon-border-adjustment-mechanism/cbam-legislation-and-guidance_en),
V1.0, © European Union, licensed [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Smeltmark
stores it unchanged and fills in values in the copies it makes.

To put it on a server, follow `server/README.md`. `server/try.sh` tries that whole setup on a laptop with
Docker, including a backup and a restore.

See `PLAN.md` for the product and build plan, and `CLAUDE.md` for the engineering rules.
