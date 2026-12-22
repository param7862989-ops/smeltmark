# Smeltmark

Turns a small Indian steel plant's bills, logs and supplier invoices into a verifier-ready
CBAM emissions pack. Full plan: `PLAN.md`.

## Layout
- `cbam_engine/` — pure-Python emissions engine: `calc.py` (one process), `plant.py` (processes that feed each other), `units.py`, `rulesets.py`, `factors.py` (standard factors for fuels, carbon and carbonates),
  `defaults.py` (EU default values for bought-in steel materials, read from `data/`), `goods.py` (which CBAM good a CN code is, and what a report must say about it),
  `allocation.py` (the free allocation that comes with each good; benchmarks in `data/eu-2025-2620.csv`).
- `config/` — Django 6 project (settings read env vars; see `.env.example`). With `DJANGO_DEBUG` off it refuses a weak secret key,
  sends every page over HTTPS and logs errors to the console. `tests/test_settings.py` starts it as a server would.
- `config/alerts.py` — error alerts by Sentry, off without `SENTRY_DSN`: what may be in one, and the log filter that hides share
  links. `/health/` (in `core/views.py`) is for an uptime check.
- `core/` — users (email OTP login), organisations, roles, tenancy (`tenancy.py`), audit log (`audit.py`).
- `core/templates/core/privacy.html` — the privacy page at `/privacy/` (DPDP Rules 2025, rules 3, 9 and 14), open to everyone. The
  contact comes from `PRIVACY_CONTACT_NAME` and `PRIVACY_CONTACT_EMAIL`; `core/checks.py` makes `check --deploy` refuse a server without it.
  `manage.py anonymise <email>` removes a person on request (shows what it would do; `--confirm` does it).
- `core/access.py` — `org_required` / `edit_required` view decorators (owner, editor and consultant may edit; viewer and verifier are read-only).
- `capture/` — `models.py` (documents, plant, processes, `ActivityRecord` entries, and `ITEMS`: what can be recorded and in
  which units), `documents.py` (taking in uploads), `pdf.py` (page images), `forms.py`, and views for documents (`views.py`),
  entries (`record_views.py`), the plant (`plant_views.py`), suppliers (`supplier_views.py`) and laboratory reports (`lab_views.py`).
- `capture/reading.py` — AI bill reading: the questions, and the rules that turn an answer into a suggestion. `gemini.py` is the only
  file that knows the AI provider; `tasks.py` is the Celery job (`config/celery.py` is the worker app).
- `capture/checks.py` — what is missing from a year or doesn't fit together (`run(year)` gives `Finding`s; `check_views.py` is the page).
- `capture/emissions.py` — gathers a year's entries, has the engine calculate them, and stores a `CalculationRun`;
  `emission_views.py` is the page.
- `capture/reports.py` — the operator's emissions report and its summary: what is still missing (`missing(year)`), and the two PDFs made
  with WeasyPrint from `operator_report.html` and `operator_summary.html`. `report_views.py` is the page.
- `capture/monitoring.py` — the monitoring plan: its source streams (`streams(year)`), what is missing, its contents, and the PDF from
  `monitoring_plan.html`. `monitoring_views.py` has the page and its forms. `_pdf_style.html` and `_identity.html` are shared by all PDFs.
- `capture/binder.py` — the evidence binder: a ZIP for the verifier with the report, the plan and every document, and an index
  (`evidence_index.html`) that traces each number. `binder_views.py` makes and serves it; it is listed on the report page.
- `capture/eu_template.py` — fills in the European Commission's own Excel file for the emissions report (the untouched file is in
  `capture/data/`): `cannot(report)`, `cells(report)` (what goes in which cell, and what is left for the user), `build(report)`. Its page
  is in `report_views.py`.
- `capture/shares.py` — share links for people without an account: the signed address and the emailed code. `share_views.py` has the
  company's page of links and the two pages the other person sees.
- `core/words.py` — Hindi: `say` makes an English sentence that remembers its pattern, `t` puts it in the reader's language on a page.
  The Hindi is in `locale/hi/LC_MESSAGES/django.po` (and the compiled `.mo`). `tests/texts.py` finds every text that needs it.
- `core/static/core/app.css` — the one stylesheet. Paint colours mark document kinds, always with a text label.
- `Dockerfile`, `server/` — the server: Caddy, website, worker, Postgres and Redis in one `compose.yml`, `backup.sh`, `restore.sh`, and
  the guide (`server/README.md`). `server/try.sh` tries all of it with throwaway data; CI runs it too.
- `docker/init.sql`, `compose.yml` — local Postgres with a non-superuser app role, and Redis for the worker.
- `tests/` — pytest (`config/settings_test.py` supplies test env defaults).

## Commands
- `brew install pango` — once; the PDF reports need it (`apt-get install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0` on Linux)
- `uv sync` — install
- `docker compose up -d` — local Postgres and Redis (needs Docker Desktop running)
- `cp .env.example .env`, then `set -a; source .env; set +a; uv run python manage.py migrate`
- `uv run python manage.py createsuperuser` — admin at /admin/ adds organisations and members
- `uv run pytest -q` — tests
- `uv run python manage.py compilemessages -l hi -i .venv` — after changing the Hindi (needs `brew install gettext`); commit the `.mo` too
- `server/try.sh` — the whole server on this computer, about a minute (needs Docker). Run it after changing `server/`, `Dockerfile`,
  settings or a dependency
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
- Rule sets are versioned (`eu-2025-2547-v2` is the current one). Never edit a published rule set; add a new version. The same
  goes for factor sets (`in-2026-v2` is the current one) and the default-value files in `cbam_engine/data/`.
- Every standard factor names its official source. For fuels, India's latest national inventory comes before the regulation's own
  table: (EU) 2025/2547, Annex II, point B.5.2. Never take a factor from a search result or a blog; open the document.
- The default-value files are extracted from the Official Journal text, never typed. A test checks that the "origin unknown"
  values (Annex IV) equal the highest value of any country (Annex I) for every code.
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
- Every view that changes data uses `edit_required`; every other company view uses `org_required`. The only exceptions are `opened` and
  `opened_file` in `share_views.py`, which check the link instead. A test opens every other address in `capture/urls.py` without an account.
- Source documents are immutable (DB trigger). A correction is a new row with `replaces` set. A wrong upload gets a `Withdrawal`
  (immutable, with a reason), never a deletion, and only while no confirmed number comes from any of its versions. It is left out
  of the list, the checks, the bill reader and new binders. The same file may come back only as another kind.
  Anything that changes later (extracted fields, confirmations) goes in its own table.
- Uploads are served only by `capture.views.document_file` and `document_page`. Never add a public MEDIA_URL.
- A `ShareLink` is for one named person and one version, and it ends. A buyer's link leads to the summary only, never to the binder or
  the full report. The address is signed with the secret key and never stored or logged by the app. It opens nothing without the code sent
  to that person's email, and each request checks again that the link hasn't ended or been withdrawn.
- An alert is built from a list of what is allowed (`alerts.clean`): the type of error, our own code lines and the page's pattern. Never
  add an error's own words, values, addresses or anything a person typed. An error that is caught but matters is logged with
  `log.exception` or `log.error`, which sends one. Values go in the log call's arguments, never in an f-string.
- The privacy page lists only what Smeltmark really keeps and does. Change it with any new personal data, use or outside service.
- Removing a person replaces their email with `former-user-<id>@removed.invalid`, ends their login, and clears share links sent to
  them. The audit log and binders can't change and keep the email: (EU) 2025/2547, Annex II, point A.2(4) asks for records for six
  years. Nobody active in the last year is removed: DPDP Rules 2025, rule 8(3).
- What a visitor opens is in the audit log as `share.view` and `share.download`, with their email as `recipient` and no actor.
- A share code's key is `share:<link id>`, so it can never log anyone in.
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
- Coal is recorded as coking, non-coking or lignite (`COAL_TYPES`). The item `coal` is only for entries from before the type was
  asked for: never offer it, never give it a factor. Bill reading takes the type only from words printed on the line.
- A `CalculationRun` is immutable (DB trigger) and holds everything its page shows, so later edits can't change it. Its
  `input_hash` is the SHA-256 of its `inputs`. Any change to the method must come with a new rule set or factor set version.
- A process whose figure is incomplete says so on the page (`left_out` in `emissions.py`), and so does every process that uses its
  steel. Today that is only the route "Other", which may or may not melt metal.
- Carbon balance: furnaces and kilns count the carbon that goes in less what stays in the product, (EU) 2025/2547, Annex I, points
  3.14.2 and 3.15.2. Rolling doesn't (3.16.2). One entry can be two inputs: sponge iron carries its maker's emissions, and the carbon
  in it burns off here (input id ending in `:carbon`).
- Alloys have no official carbon content, so `ActivityRecord.carbon` comes from the supplier's test certificate. Every other
  material uses the regulation's Table 3 or 5 (India's inventory prints none for steel), unless a laboratory analysed it.
- A `CarbonReading` is one sample on a laboratory's report: (EU) 2025/2547, Annex II, point B.5.4. It counts only for the months its
  sample stands for; several in one month are averaged; other months keep the standard value. The laboratory is accredited to ISO/IEC
  17025, or economically independent with a reason why no accredited one was used (B.5.4.3). Never accept a plant's own spectrometer.
- Carbon measured in the material but not in the steel stops the calculation, because it can make the figure too low. That is our own
  rule, not the regulation's. Measuring only the steel is allowed.
- A `Finding` with `must_fix` stops the calculation. The regulation sets no limit for yield, so `LOW_SHARE` in `checks.py` is our own
  rule of thumb and only ever a warning.
- The report's contents are the template in (EU) 2025/2547, Annex IV, point 1.1, and the summary's point 1.2, with the point numbers
  printed beside each heading. EU buyers may see the summary, so it never shows tonnes made, fuel, electricity or materials bought.
- Free allocation follows (EU) 2025/2620 and is worked out when a report is made, then stored in its `details`. Column A of the
  benchmarks is for the plant's own processes; column B is only for bought materials whose maker has no verified figure, by the
  route in the default-value file. Its rules are versioned too (`eu-2025-2620-v1`). It is not netted off the emissions anywhere.
  Everything in it comes from a `CalculationRun` and the report's own stored `details`, never from live tables.
- An `EmissionsReport` is immutable (DB trigger); a correction is a new version. It is a draft until December is in the calculation.
- If the plant does something the calculation can't handle (`CANNOT` in `reports.py`), there is no report. Never print a figure that
  is known to be wrong, and never assume an answer: a question nobody answered stops the report.
- `emissions.same` compares the stored results too, so a renamed supplier or a new CN code also asks for a new calculation.
- The monitoring plan's contents are the template in (EU) 2025/2547, Annex II, point A.5, with its 22 point numbers printed beside the
  headings. It needs no calculation, so it can be made before the year's data is in. What the calculation can't handle stops it too.
- `method_of` and `factors_of` in `monitoring.py` say in words what `emissions.py` does. Change them together; a test compares the two.
- A `MonitoringPlan` is immutable (DB trigger). A new version needs a reason for the change (points A.2(2) and (3)). A supplier's new
  figures or another lab sample must not change the plan: it states the rule, not the data.
- The plan says only what Smeltmark really does. Don't add a claim, such as backups, before it is true.
- One CN code belongs to one process (Article 4(1) and (6)). The plan refuses two processes that make the same code.
- No EU text defines an evidence binder. Its contents follow what a verifier shall receive: (EU) 2025/2551, Annex II, point 2.3, whose
  letters are printed in the index. It needs a report and a plan that both match what is recorded, because it reads who confirmed
  each number from the live entries.
- An `EvidenceBinder` is immutable (DB trigger). Only the index is stored, and it holds every other file's SHA-256. The ZIP is
  put together at download, and a file that doesn't match its fingerprint stops it.
- A document keeps its number in later versions of a year's binder, and a number is never given to another document.
- Names inside the ZIP come from `_file_name`: never trust the name of an upload.
- The EU Excel file is the Commission's "Operator's emissions report template" V1.0 (18 December 2026, CC BY 4.0, credited on the page and
  in the README). Never edit the file or open and save it with a library or with Excel: `eu_template.py` writes input cells in its XML and
  refuses formula cells. A new version of the template is a new file, and every cell address in `eu_template.py` has to be checked again.
- The EU file is made at download, from the stored report and the year's newest monitoring plan. Its SHA-256 goes into the audit log. The
  template does its own calculation, so `cannot` must refuse every report for which that would give other emissions than ours.
- The EU file shows everything: tonnes, fuel, purchases. A plant that isn't in the CBAM Registry has to give its buyer the whole file
  (user manual, page 4). The page says so. Our own summary PDF still never shows them.
- Python writes English only, in every language of the page, because its text ends up in calculations, reports, plans, binders, the EU file
  and the audit log. A sentence people see is `say("... %(name)s ...", name=...)`, never an f-string. Only a template (`|t`) or a message
  (`t(...)`) translates it. A sentence with values that is stored needs `stored(...)`, so that a page can recognise the English.
- Values named `item`, `country`, `month` and `until` in `say` are our own words and get translated. Never use those names for something
  a person typed.
- PDFs are rendered through `reports.in_english`. What goes to a verifier or the EU is always in English.
- Every new text on a page needs Hindi: write it in `django.po` by hand. Never run `makemessages`, which can't see the names of fields and
  choices. The tests list what is missing or left over, and open the pages to look for English.
- On a server only Caddy publishes ports. No log may hold the address of a share link: Caddy leaves addresses out, and Gunicorn uses
  `HideShares`. Secrets are only in `server/.env`, and `.dockerignore` keeps them out of the image.
- `backup.sh` dumps as the database's admin user, because row-level security hides rows from the app's role. The database goes first and
  the files after it. `restore.sh` refuses a database that isn't empty. No server script deletes by a path from a variable.
- The admin has no password page: `/admin/login/` leads to the login by emailed code, which limits guesses.
- PDFium is not thread-safe: only call it through `capture/pdf.py`, which holds a lock.

## Known gaps
- Login is email OTP only; phone/SMS OTP needs a provider. Email goes by Amazon SES over SMTP when `EMAIL_HOST` is set (README),
  and is printed in the console otherwise. A failed send is logged and its code thrown away (`otp.NotSent`). Bounces and complaints
  aren't tracked.
- Phase 3 steps: 3a documents (done), 3b plant, entries and the confirm screen (done), 3c worker and AI bill reading (done), 3d supplier (precursor) data
  (done).
- Phase 4, checks and calculation: 4a official factors and default values (done), 4b checks (done), 4c the calculation for the
  whole plant (done), 4d process emissions (done).
- Phase 5, the outputs: 5a the operator's emissions report (done), 5b its summary with free allocation (done), 5c laboratory
  readings of carbon (done), 5d the monitoring plan (done), 5e the evidence binder (done), 5f the EU's Excel file (done),
  5g share links (done). Phase 5 is complete.
- Phase 6, before the pilots: 6a server settings (done), 6b email by SES (done), 6c S3 (done), 6f withdrawing an upload (done), 6g DPDP (done).
  6e error alerts (done).
  6h Hindi (done).
  The EU file was checked in Excel for the web (below).
  6d hosting: built and tried on a laptop only (done). No server, domain or bucket exists yet; `server/README.md` has the steps.
  Next: real bills checked by hand, then the real server.
- The filled EU file was recalculated for made-up plants, two in LibreOffice and two in Excel for the web (22 December 2026). The plant's
  emissions, emissions per tonne, free allocation and share of default values matched ours. Tests check the cells we fill in, not the
  template's results.
- In Excel for the web the template's `CELL("filename")` fails, and its fallback names the wrong sheet. So it says "CN Code not defined for
  this process" beside every good, and 11 links in `a_Contents` give `#N/A`. That is the Commission's file, not our cells; the page tells
  people to use Excel on a computer. No filled file has been opened there yet, because the user has no paid Excel. In the untouched
  template the names saved by Excel are right. Ask the first person with desktop Excel to check that `U90` of `I_Processes&Products` doesn't
  say it, before a customer relies on the file.
- The EU file counts a plant's own steel as having no default values in it; our report follows them through. `shares` lists both figures.
- The user adds to the EU file by hand: the verifier, the tonnes of intermediate steel that left the plant, and a main reducing agent that
  the report doesn't name. Nothing reads the file back. Its sheets on heat and electricity (`G` and `H`) stay empty.
  Purchases are entered as the tonnes used, because stock isn't recorded.
- The EU file doesn't fit a process with several kinds of goods, steel used from a process that makes several CN codes, or one CN code
  in two processes. The page says why.
- Alerts and the uptime check are built but not switched on: both need an account, with hosting. `/health/` doesn't look at the worker. A
  worker that has died is noticed only when a document can't be handed over, or when someone asks again for one that was never read.
- Nothing about Oracle was tried: the free server, its firewall, Email Delivery (port 465) or its bucket. `try.sh` used a folder in place of
  the bucket, Caddy's own certificate in place of a public one, and sent no email.
- A failed backup tells nobody unless `BACKUP_PING_URL` is set. A person who was removed stays in the backups for up to 14 days, and a
  restore brings them back. The privacy page doesn't name a hosting company or mention backups yet: change it when the server is real.
- HSTS is one hour until HTTPS has run for a week, then set it to a year. Subdomains and preloading are decided with the domain.
  No Content-Security-Policy yet: two templates still have inline script.
- Share links need working email, like login. Changing `DJANGO_SECRET_KEY` ends every link. Behind a proxy, set
  `SECURE_PROXY_SSL_HEADER` and the allowed hosts, or the address of a new link will be wrong.
- The app emails only the code; the user sends the link. A link can't be extended, only replaced. Visitors can't upload or comment.
- The EU Excel file and the plant's verification report can't be shared by link: the file has to be completed in Excel first, and the app
  stores neither. A plant that isn't in the CBAM Registry has to send both to its buyer itself.
- "Other evidence" documents have no year, so every new binder holds all of them. Nothing says which meter a calibration certificate
  belongs to.
- The plant's own verification report of the year before isn't stored, nor what was corrected after it. From 2027 the binder's index tells
  the verifier to ask for them ((EU) 2025/2551, Annex II, point 2.3(f) and (g)).
- The binder doesn't list corrections of entries; they are in the activity log. An index row names the document, not the page in it.
- A binder is built in one web request, on the server's disk. With S3 and very large years this may need the worker.
- The emissions report doesn't check for one CN code in two processes; only the monitoring plan does. Entries can't be moved to another
  process in bulk, so merging two processes means editing each entry.
- What the plan says about meters, methods and controls isn't kept per year, only in the plans made from it. A new version for a past
  year would describe today's methods.
- A stream has one meter. If two scales weigh the same thing, they have to be set up as one. The plan doesn't store calibration dates.
- Iron ore isn't recorded, so it is missing from the plan's diagram for a sponge iron kiln. The process description has to mention it.
- A supplier's UN/LOCODE, address, coordinates and production route (Annex II, point E(2)) aren't stored. They are in its verification
  report; without one, the EU default value applies (point E(3)).
- Whether electricity made in one process is used in another (point A.5(17)(d)) isn't asked. It only matters for indirect emissions.
- The stock correction (point B.4.1(b)) is described in the plan, but the app doesn't record stock or check that it was done.
- The Commission must revise the CBAM benchmarks in 2027 ((EU) 2025/2620, recital 19). Check for a replacement before each year's first
  final report. Steel counts as high alloy from 8% alloys; the "high surface quality" part of that definition (point 5.2.3) isn't asked.
- The total in the summary (its point 5) with the emissions per tonne lets a buyer estimate output. The regulation requires both.
- Bill reading was tried on 13 real documents published online (22 December 2026): 8 electricity bills (Maharashtra 6, Gujarat 1,
  Rajasthan 1), one gas invoice and 4 invoices for building materials. No real bill was found for diesel, furnace oil, coal, scrap,
  sponge iron or alloys, nor from Chhattisgarh, Odisha, Punjab, Jharkhand or West Bengal, and only clean PDFs and scans, no phone photos of
  power bills. Try those before relying on it. Real bills never go into the repository; tests hold only the lines the AI copied.
- The "billing month" printed on a bill isn't used: Rajasthan's December bill, and Maharashtra's for low-tension supply, are for November.
  Without both reading dates on the bill, the person chooses the month.
- With rooftop solar, the bill's total is after taking off what was sent to the grid, and that is what gets suggested. With open access it
  is everything drawn, including the plant's own solar power. Neither changes the emissions, because electricity doesn't count for steel.
- Production logs are typed in, not read. Only the first 10 pages of a PDF are read.
- The Gemini key is on the free tier for now; the user is moving it to a paid one.
- Uploads go to local disk, or to S3 when `AWS_STORAGE_BUCKET_NAME` is set (README). The bucket's privacy and versioning are set in
  AWS, not checked by the app. Code reaches stored files only through Django's storage, never a path: `tests/test_storage.py` runs
  uploads, page images, reports, the binder and share links against S3 imitated by moto.
- Uploads take PDF, JPEG and PNG only. No spreadsheets. A wrong kind is fixed by withdrawing and adding the file again. A withdrawal
  can't be undone, and an old version of a withdrawn document still blocks the same file from being added again.
- Gas sold by volume is taken at the standard 10,000 kcal per SCM. Bills often print the real heat value; using it would be more
  exact. The same goes for a lab analysis of coal, and for the density printed on a diesel invoice.
- India's coal factors were checked on 22 December 2026 against its April 2026 inventory and Common Reporting Tables (CRT), and stay as they
  are. Coking coal (23.66 GJ/t, 25.55 tC/TJ) and lignite (9.8, 28.9) are printed there for 2022 (Table 1.A(b)). For non-coking coal that table
  prints the average for all of India, 18.26 and 26.28, which India uses only to cross-check its total. Ours, 17.09 and 26.39, are the ones for
  steel in the 2024 report (BUR-4, Table 2.8, one column with electricity). The regulation wants the factors a country used (B.5.2), and the
  inventory says steel used the electricity sector's. Its 2022 electricity totals work back to 26.40. The 17.09 itself isn't printed again for 2022: a
  verifier may ask, and the average would make emissions from this coal 6.4% higher. That would be a new factor set, not an edit.
- An entry belongs to one calendar month. A bill that spans two months is not split by days.
- No `ReportingPeriod` table: a report keeps its own copy of everything, so later edits can't change it. Nothing stops edits to a year
  that has been reported; the report page then says the report no longer matches.
- No report for plants with processes outside CBAM, continuous CO2 meters, biomass, bought, sold or shared heat, waste gases, CO2
  capture, power from waste heat or steam, or a process with the route "Other".
- Generator fuel counts in full; the method allows taking off the electricity made (Annex III, equation 55).
- UN/LOCODEs are checked for their form only, not against the UN's list. The operator's name is the organisation's name, set in the admin.
- Alloy percentages and the pre-consumer share of scrap are typed in once a year, with no document behind them.
- Nothing checks that a bill split across processes adds up to the bill's total: the total isn't stored as a confirmed number.
- The checks don't compare steel with material for a sponge iron kiln (its ore isn't recorded), and don't check that a process
  used no more of another process's steel than was made. A warning can't be dismissed with a reason yet.
- The checks expect every month from January. A process that started later needs a 0 entered by hand for each month before it.
- One plant per company (a constraint on `Installation`). CN codes are only checked for 8 digits and 72, 73 or 2601, not
  against the CBAM Annex I list.
- The Hindi hasn't been read by anyone at a plant, or by a lawyer (the privacy page). Do that before the first pilot. Still in English on
  a Hindi page: country names except India, names of official sources, event names in the activity log, and the admin in part. The language
  is kept in a cookie, not in the account, so it is chosen again in each browser.
- DPDP duties (rules 3 and 5 to 16) start about 13 May 2027. Whether an EU rule counts as "any law" for keeping data under section
  12(3) of the Act is a question for a lawyer. There is no breach-notice procedure (rule 7),
  no form for requests (they come by email), and no nominee (section 14) is stored. Users are still deleted only by anonymising.
  The page says Gemini is asked not to store bills: that holds only while requests set `"store": false`.
- Without laboratory readings, carbon in scrap, iron and the steel made is the regulation's standard value (steel: 1.09%). Most steel
  holds far less, so the standard value can make the figure too low. The regulation allows it; the emissions page offers the other way.
- Laboratory readings are typed in, not read by AI. Several in one month are averaged evenly, not by the size of each heat. They are per
  process, not per CN code. The regulation's proof that an unaccredited laboratory is competent isn't stored, only the reason.
- Limestone and dolomite count as pure rock. Carbon in slag, dust and kiln char isn't subtracted, which errs on the high side.
- Electrodes and carbon are entered as used. Nothing tracks stock, so a year's purchases may be entered by mistake.
- EU default values cover iron and steel only (CN chapters 72 and 73), from (EU) 2025/2621 as replaced by (EU) 2026/1740. The
  Commission must revise them by the end of 2027. Iron ore pellets (2601 12 00) are left out; `defaults.py` says why.
- Bought materials of one CN code are always averaged over the plant (Article 14(2)). Proving which maker's went where, to use each
  one's own figure (Article 14(3)), isn't supported.
- A calculation covers only the months that are over. Indirect emissions aren't calculated or shown at all.
- Electricity is recorded but doesn't count for steel, so there are no grid factors yet. The EU's own table of them (Annex II of
  (EU) 2025/2621) is International Energy Agency data that needs a paid licence for commercial use. Don't copy it in.
- An entry may lack its maker; the page and the checks flag it as `must_fix`.
- Supplier figures are per calendar year. A report for another period (Article 13) has no place yet. Verification reports are
  typed in, not read by AI.
- Bought-in flat products (CN 7208 to 7212), which tube makers use, can't be recorded as a material yet, so
  the checks will say such a process has no material.
- No golden tests from the Commission's worked examples yet.
