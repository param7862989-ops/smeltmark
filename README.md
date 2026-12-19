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

See `PLAN.md` for the product and build plan, and `CLAUDE.md` for the engineering rules.
