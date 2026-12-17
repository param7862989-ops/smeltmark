# CBAM platform

Turns a small Indian steel plant's bills, logs and supplier invoices into a verifier-ready
CBAM emissions pack. Full plan: `PLAN.md`.

## Layout
- `cbam_engine/` — pure-Python emissions engine (`calc.py`, `units.py`, `rulesets.py`).
- `config/` — Django 6 project (settings read env vars; see `.env.example`).
- `tests/` — pytest.

## Commands
- `uv sync` — install
- `uv run pytest -q` — tests
- `uv run ruff check . && uv run ruff format --check .` — lint
- `set -a; source .env; set +a; uv run python manage.py runserver` — run (needs Postgres)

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
- Every row will carry an organisation id (Postgres row-level security); a cross-tenant leak
  is the worst possible bug.

## Known gaps (engine v1)
- No process emissions (carbonates, electrodes, mass balance) yet.
- No EU default values table; precursor SEE is supplied by the caller.
- The CN list for "indirect emissions count" in `rulesets.py` needs checking against the regulation.
- No golden tests from the Commission's worked examples yet.
