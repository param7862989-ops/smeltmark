# Smeltmark

Turns a small Indian steel plant's bills, logs and supplier invoices into a verifier-ready
CBAM emissions pack. Full plan: `PLAN.md`.

## Layout
- `cbam_engine/` — pure-Python emissions engine (`calc.py`, `units.py`, `rulesets.py`).
- `config/` — Django 6 project (settings read env vars; see `.env.example`).
- `core/` — users (email OTP login), organisations, roles, tenancy (`tenancy.py`), audit log (`audit.py`).
- `core/access.py` — `org_required` / `edit_required` view decorators (owner, editor and consultant may edit; viewer and verifier are read-only).
- `capture/` — `models.py` (documents, plant, processes, `ActivityRecord` entries, and `ITEMS`: what can be recorded and in
  which units), `documents.py` (taking in uploads), `pdf.py` (page images), `forms.py`, and views for documents (`views.py`),
  entries (`record_views.py`), the plant (`plant_views.py`) and suppliers (`supplier_views.py`).
- `capture/reading.py` — AI bill reading: the questions, and the rules that turn an answer into a suggestion. `gemini.py` is the only
  file that knows the AI provider; `tasks.py` is the Celery job (`config/celery.py` is the worker app).
- `core/static/core/app.css` — the one stylesheet. Paint colours mark document kinds, always with a text label.
- `docker/init.sql`, `compose.yml` — local Postgres with a non-superuser app role, and Redis for the worker.
- `tests/` — pytest (`config/settings_test.py` supplies test env defaults).

## Commands
- `uv sync` — install
- `docker compose up -d` — local Postgres and Redis (needs Docker Desktop running)
- `cp .env.example .env`, then `set -a; source .env; set +a; uv run python manage.py migrate`
- `uv run python manage.py createsuperuser` — admin at /admin/ adds organisations and members
- `uv run pytest -q` — tests
- `uv run ruff check . && uv run ruff format --check .` — lint
- `set -a; source .env; set +a; uv run python manage.py runserver` — run (needs Postgres)
- `set -a; source .env; set +a; uv run celery -A config worker -l info` — the bill reader, in a second terminal (needs Redis and
  `GEMINI_API_KEY`). Restart it after changing code. Without it, everything else works and numbers are typed in.

## Rules that matter
- **Never commit or push.** Stop after each phase and give the user the exact git commands.
  Never run `gh repo create` or similar either; hand the user the command.
- Work in small phases, one step per session (see "Build plan" in `PLAN.md`).
- The engine never calls an LLM and never imports Django, a database or the network.
  The LLM only extracts numbers from uploaded bills; a person confirms them before use.
- Money and emissions use `Decimal`, never float. Every value carries a unit;
  an unknown conversion raises `UnitError` and stops the run.
- Every output line keeps the ids of the inputs it came from (`Line.sources`).
- Rule sets are versioned (`eu-2025-2547-v1`). Never edit a published rule set; add a new version.
- No change without tests. Engine changes are test-first, with hand-worked or official
  worked examples as golden cases.
- Check method changes against the Official Journal text of Implementing Regulation
  (EU) 2025/2547, not against `PLAN.md`'s summary.
- A cross-tenant leak is the worst possible bug. Every tenant table subclasses
  `core.models.TenantModel` and its migration adds `core.tenancy.enable_rls("<table>")`, plus a
  test that reads across tenants. With no tenant set, RLS shows no rows (fail closed).
  Background jobs wrap work in `with tenant(org_id):`.
- The app's DB role must never be a superuser or have BYPASSRLS (a test checks this).
- The audit log is append-only (DB trigger). Record events with `core.audit.record(...)`.
- Organisation and Membership are access-control tables: guarded in app code, not RLS.
- Every view that changes data uses `edit_required`; every other company view uses `org_required`.
- Source documents are immutable (DB trigger). A correction is a new row with `replaces` set.
  Anything that changes later (extracted fields, confirmations) goes in its own table.
- Files are served only by `capture.views.document_file` and `document_page`. Never add a public MEDIA_URL.
- An `ActivityRecord` is a number a named person confirmed. It has a document, or a note and a signature. Bill-reading
  output must never be written there directly. Edits and removals put the old value in the audit log.
- Never guess a number or unit for the user: ambiguous digits are refused, and a unit is filled in only when it is printed
  on the document and in `reading.UNITS`.
- The AI only copies what is printed; the rules in `capture/reading.py` decide. What they can't settle stays blank with the
  reason. kVAh is never taken as kWh. A `Reading` is shown only to people who can confirm it, never to viewers or verifiers.
- Gemini requests set `"store": false`; without it Google keeps each bill for up to 55 days. Jobs carry ids, never bill contents.
  Photos are re-encoded first, which drops their GPS position. Tests never call Gemini.
- A supplier's own emission figures (`SupplierFigures`) come only from a report by an accredited verifier that covers the
  year: (EU) 2025/2547, Annex II, points 4 and 5. Anything else means the EU default value, so never add a field for an
  unverified figure. `Item.cn` marks the materials that carry emissions, from Annex I of (EU) 2023/956.
- PDFium is not thread-safe: only call it through `capture/pdf.py`, which holds a lock.

## Known gaps
- Login is email OTP only; phone/SMS OTP needs a provider. Email prints to the console until SMTP/SES is set.
- Phase 3 steps: 3a documents (done), 3b plant, entries and the confirm screen (done), 3c worker and AI bill reading (done), 3d supplier (precursor) data
  (done). Phase 3 is complete; the next step in `PLAN.md` is checks and calculation.
- Bill reading was tried on made-up bills only. Try it on real ones from each state before relying on it.
- Production logs are typed in, not read. Only the first 10 pages of a PDF are read.
- The Gemini key is on the free tier for now; the user is moving it to a paid one.
- Uploads are stored on local disk; S3 and production static-file serving come with deployment.
- Uploads take PDF, JPEG and PNG only. No spreadsheets, and no way to withdraw a wrong upload or
  change its kind yet.
- Entries accept L, kL, SCM and MMBtu because bills use them, but the engine can't convert them yet (it raises
  `UnitError`). The calculation step needs density and heat-value factors first.
- An entry belongs to one calendar month. A bill that spans two months is not split by days.
- No `ReportingPeriod` table yet: it exists to lock a period once a report is issued, so it comes with reports.
- Nothing checks that a bill split across processes adds up to the bill's total; that belongs to the checks step.
- One plant per company (a constraint on `Installation`). CN codes are only checked for 8 digits and 72, 73 or 2601, not
  against the CBAM Annex I list.
- The interface is English only; Hindi is in the MVP scope.
- Deleting a user with audit events is blocked (PROTECT); DPDP deletion will need anonymising.
- No process emissions (carbonates, electrodes, mass balance) yet.
- No EU default values table; precursor SEE is supplied by the caller. Until there is one, a supplied good without
  verified figures can't be calculated.
- The CN list for "indirect emissions count" in `rulesets.py` was checked against Annexes I and II of (EU) 2023/956
  (consolidated 2025-10-20) on 2026-12-17. One code is missing: 2601 12 00, iron ore pellets and sinter. Add it in a new
  rule set, test-first.
- The calculation step must also: count goods made in the EU, Iceland, Liechtenstein, Norway or Switzerland as zero (Annex
  III of (EU) 2025/2547), average several makers of one CN code by weight (Article 14), and follow `made_in` from one of our
  processes to the next.
- An entry may lack its maker; the page flags it. The checks step must refuse to calculate until it is given.
- Supplier figures are per calendar year. A report for another period (Article 13) has no place yet. Verification reports are
  typed in, not read by AI.
- Bought-in flat products (CN 7208 to 7212), which tube makers use, can't be recorded as a material yet.
- No golden tests from the Commission's worked examples yet.
