> Source: https://claude.ai/artifact/HF6bsRjLNUbcZZ8T5y8A2F (exported 2026-12-17)

# CBAM data platform: pick and build plan

2026-12-16 · Vizy Chico

## Why this pick

I pick a CBAM emissions-data platform for small Indian steel and aluminium exporters. It is the only idea on the shortlist where the buyer already loses money every month they wait.
- **A forced, dated need.** The EU's Carbon Border Adjustment Mechanism (CBAM) has been in its definitive phase since 1 January 2026. Third-party verification is mandatory, and each shipment's emissions must be reported ([ORF](https://www.orfonline.org/expert-speak/it-s-not-the-carbon-tax-it-s-the-paperwork)).
- **Visible lost revenue.** EU buyers have stopped or delayed orders from MSMEs in Gujarat and West Bengal, and a Kolkata firm puts its compliance cost at Rs 50 lakh to Rs 1 crore ([Down To Earth](https://www.downtoearth.org.in/economy/eus-carbon-rules-enter-implementation-phase-putting-indian-msmes-under-pressure)).
- **The buyer signs fast.** The owner of an MSME decides alone. There is no tender, and the price is compared with a consultant's fee, not with zero.
- **Pure software, buildable now.** No cameras, no hardware, no model training before the first sale. The core is careful calculation, data capture and documents, which Claude Code builds well.
- **Defensible over time.** Each exporter's data depends on its suppliers' data (scrap, sponge iron, electricity). If suppliers in a cluster share data inside the platform, a rival has to rebuild that network.
- **Social impact.** It protects MSME jobs in export clusters and shows each plant where its emissions come from, which is the first step to cutting them.

**What would change my mind:** if 10 exporter conversations show that EU buyers are absorbing the paperwork themselves, or that a free government tool covers the need. The 30-day validation in the build plan tests exactly this.

## What CBAM asks of an Indian exporter

The EU importer files the declaration and pays, but only the Indian plant has the data. The first annual declaration, covering all of 2026's imports, is due on 30 September 2027 ([HSF Kramer](https://www.hsfkramer.com/notes/energy/2026-posts/operationalisation-and-simplification-of-the-eu-cbam)). Importers will chase their Indian suppliers for verified data through the first nine months of 2027, so that is the selling window.
- **Actual data or a penalty.** An importer can use the actual emissions or the EU default values. Defaults use the exporting country's average plus a mark-up. Where reliable country data is missing, they use the average of the ten highest emitters, so clean data from a plant saves its buyer money ([HSF Kramer](https://www.hsfkramer.com/notes/energy/2026-posts/operationalisation-and-simplification-of-the-eu-cbam)).
- **A monitoring plan.** Implementing Regulation (EU) 2025/2547 lists 22 requirements. They include the installation and its processes, goods by CN code, precursors and their suppliers, the method for each process, and allocation of emissions to products ([SCS Global](https://www.scsglobalservices.com/blog/what-eu-importers-and-non-eu-manufacturers-need-to-understand-about-cbam-verification)).
- **Records behind every number.** These are fuel and electricity use, production quantities, precursor data, allocation workings and quality checks.
- **Third-party verification.** An EU-accredited verifier checks the data, about two-thirds remotely and one-third on site, and gives a reasonable-assurance statement. The verifier may not prepare the calculations or consult ([SCS Global](https://www.scsglobalservices.com/blog/what-eu-importers-and-non-eu-manufacturers-need-to-understand-about-cbam-verification)). That split leaves the preparer role open, and that role is the product.
- **Small importers exempt.** EU importers bringing in under 50 tonnes a year are out of scope, but the rule still covers over 99% of the emissions ([European Commission](https://taxation-customs.ec.europa.eu/news/officially-published-simplifications-carbon-border-adjustment-mechanism-cbam-2025-10-20_en)).

The legal texts to build against are the implementing acts listed on the [Commission's CBAM legislation page](https://taxation-customs.ec.europa.eu/carbon-border-adjustment-mechanism/cbam-legislation-and-guidance_en), mainly 2025/2547 (the calculation method) and the default-values act.

## The product

The product turns a small plant's bills, production logs and supplier invoices into a verifier-ready CBAM emissions pack for each product, plus the data file the EU buyer needs. Working name: a "CBAM desk".

**Users**

| User | What they do in the product | Why they care |
|---|---|---|
| Plant owner or export manager | Uploads bills and logs, answers guided questions, sends data to buyers | Keeps EU orders and avoids default-value pricing |
| Plant accountant or supervisor | Enters monthly fuel, power and production data | It replaces spreadsheets the verifier will reject |
| Supplier (scrap, sponge iron, billets) | Shares its own emissions data with customers on the platform | Its customers ask for it, and it can reuse the same data |
| EU importer | Receives the supplier's data file and checks status | Needs actual data before 30 September 2027 |
| Verifier (read-only) | Reviews the evidence trail and comments | Faster, cheaper verification |
| Partner consultant | Runs many client plants from one login | Serves more clients per person |

**Core workflow**
- Set up the installation: processes, production route (for example induction furnace or rolling mill), and the CN codes it exports.
- Collect activity data each month: electricity bills (units and the supplier's grid factor), fuel invoices (coal, LPG, diesel, natural gas), raw-material and output tonnages.
- Pull in precursor data from suppliers on the platform, or fall back to defaults, and mark which is which.
- Calculate direct, indirect and precursor emissions for each product using the 2025/2547 method. Every number links back to its source document.
- Run checks (mass balance, outliers against past months, missing evidence) before anything leaves the plant.
- Produce outputs: the monitoring plan, the emissions report, the evidence binder for the verifier, and the buyer's data file in the EU's communication format.
- Share with the verifier and the EU buyer through controlled links, and record who saw what.

**MVP scope (first 90 days)**
- In: one sector (iron and steel, secondary routes common in MSMEs), steps 1 to 7 for a single installation, English and Hindi, OCR on electricity bills, a PDF and spreadsheet export, manual supplier data entry.
- Out for now: aluminium, live supplier network, payment of certificates, ERP integrations, any carbon-reduction advice.

## System architecture and data flow

Data moves in one direction: documents in, confirmed activity data, a calculation run, then issued reports. Nothing reaches a buyer or verifier without passing the checks.

_(Diagram in the source doc: system architecture · one app, three services)_

The worker sends bill images to the LLM and saves the extracted fields as unconfirmed. A person confirms them against the image, and only then can the engine use them. Each calculation run stores a hash of its inputs and its rule-set version, so a verifier can rerun it and get the same numbers.

## Tech stack

One Python web app (a monolith), one Postgres database and one background worker. That is enough for the first 100 plants. The work is forms, documents, careful arithmetic and an audit trail, not heavy traffic, so splitting into microservices would only slow a small team down.

| Layer | Choice | Why | Alternative considered |
|---|---|---|---|
| Web app and API | Django 5 (Python) | Built-in auth, admin, forms, translations and ORM. Python also suits the calculation and document code | Next.js with a separate Python service: two codebases for one founder |
| Screens | Django templates with HTMX, React only for the data-entry grid | Fast to build, works on slow connections and cheap phones | A full React single-page app: more code, no gain for forms |
| Database | PostgreSQL 16 | Exact decimals, strong constraints, row-level security for tenant isolation | MongoDB: weak for linked, audited records |
| Background jobs | Celery with Redis | Bill reading and report generation run off the request | Django-Q: simpler but less proven at scale |
| File storage | AWS S3, Mumbai region, encrypted | Bills and evidence stay in India, with versioning | Local disk: no backups or versioning |
| Reading bills | An LLM with vision (Claude) for extraction into a fixed schema, always confirmed by the user | Indian electricity bills vary by state, so templates break | AWS Textract: good at tables, still needs per-state mapping |
| Emissions engine | Plain Python with `Decimal`, versioned rule sets, no LLM | Every number must be exact and repeatable for a verifier | A spreadsheet engine: hard to test and audit |
| Documents out | WeasyPrint for PDF, the Commission's own Excel template filled in directly | The buyer's data file is a spreadsheet and the verifier wants PDFs | A paid document API: cost per page |
| Login | Email or phone OTP, roles per organisation | MSME owners rarely use passwords well | Social login: not trusted by exporters |
| Hosting | AWS Mumbai (ECS Fargate or a single EC2 to start) | Data residency, and grows without a rewrite | Render or Railway: fine for a demo, weaker on residency |
| Monitoring | Sentry for errors, simple uptime checks | Catches failures before a customer does | Full observability stack: too early |
| Tests | pytest, with golden cases from the EU's worked examples | Proves the engine matches the official method | Manual checking: will not survive rule updates |

**Where AI is used, and where it is not.** The LLM reads documents and explains rules in Hindi or English. It never produces an emissions number. Every extracted value is shown to the user beside the source image for confirmation before it enters a calculation.

## Data model and the emissions engine

Every number in a report must trace back to a document a verifier can open. The data model is built around that chain: source document, then activity record, then calculation run, then report.

| Table | Holds | Key rule |
|---|---|---|
| Organisation, User, Membership | Companies, people and their role in each company | Every other row carries an organisation id, and Postgres row-level security enforces it |
| Installation, Process | A plant and its production processes | A process lists the goods (CN codes) it makes |
| ReportingPeriod | A month or year being reported | Locked once a report is issued |
| SourceDocument | Uploaded bill or log, its file hash, extracted fields, who confirmed them | Files are never overwritten, only new versions added |
| ActivityRecord | A quantity with unit, period and process, for example 41,200 kWh in March | Must point to a confirmed SourceDocument or a signed manual entry |
| EmissionFactor | Factor value, unit, source and version | Comes from the EU rule set, never typed in freely |
| PrecursorInput | Purchased input with supplier, tonnes and its embedded emissions | Marked as actual or default |
| CalculationRun | Rule-set version, hash of all inputs, results | Runs again from the same inputs give the same result |
| Report, ShareLink | Issued documents and who can see them | Links expire and every view is logged |
| AuditEvent | Who did what, when | Append-only |

**How the engine works.** For each good, it adds the direct emissions of its process to the emissions carried in by precursors, then divides by the output. In outline, following Implementing Regulation 2025/2547:

```
SEE_g = \frac{AttrEm_g + \sum_i M_i \, SEE_i}{AL_g}
```

Here SEE is specific embedded emissions in tonnes CO2e per tonne of product, AttrEm the direct emissions attributed to the process, M_i the tonnes of each precursor used with its own SEE_i, and AL the tonnes produced. Fuel emissions come from the standard calculation method:

```
Em_{fuel} = AD \times NCV \times EF \times OF
```

That is activity data times net calorific value, emission factor and oxidation factor. Indirect emissions from electricity are worked out too, and the rule set decides whether they count for that type of good.

**Engine design rules**
- Pure functions in a separate Python package with no database or web code, so it can be tested alone.
- Each rule set is versioned (for example `eu-2025-2547-v1`). A report records the version it used, so a rule change never silently alters an issued number.
- `Decimal` arithmetic with units carried on every value, and a conversion error stops the run.
- Every output line keeps the list of input ids it came from, which drives the evidence binder.

Before coding, the method must be checked against the published regulation text and the Commission's guidance, not this summary.

## Security, privacy and audit trail

The data is commercially sensitive: production volumes, energy costs and supplier names tell a rival a lot. Treat a leak between customers as the worst possible failure.
- **Tenant isolation:** every row carries an organisation id, enforced by Postgres row-level security as well as application code, with automated tests that try to read across tenants.
- **Supplier sharing by consent:** a supplier's data reaches a customer only through an explicit, revocable grant, scoped to named products and periods.
- **Encryption:** TLS everywhere, S3 and database encryption at rest, and keys in AWS KMS.
- **Data residency:** all storage in the AWS Mumbai region.
- **Personal data:** little is held beyond user names, emails and phones, but the DPDP Act's core duties apply from May 2027 ([Taxmann](https://www.taxmann.com/post/blog/analysis-indias-dpdp-act-and-rules/)). Build consent notices, deletion on request and breach-notice steps in from the start.
- **Audit trail:** an append-only log of uploads, confirmations, edits, calculation runs and share-link views. Verifiers rely on this.
- **Access:** roles per organisation (owner, editor, viewer, verifier, consultant), OTP login, and short-lived share links.
- **AI data handling:** send bill images to the LLM provider only under terms that exclude training on the data, and tell customers so in the contract.
- **Backups:** daily database snapshots and S3 versioning, with a restore tested every quarter.

## Build plan with Claude Code

Build in four phases, and do not start a phase until the last one's gate is met. Week 1 is the week you start. Week 24 lands well before the September 2027 deadline if you start in January.

_(Diagram in the source doc: roadmap · 4 phases, each with a gate)_

**How each phase runs in Claude Code**
- **Set up the repository.** Write a `CLAUDE.md` with the rules that matter: the engine never calls an LLM, every value carries units, every output links to its inputs, and no change merges without tests. Add pytest, ruff and a CI workflow on GitHub.
- **Validate (weeks 1 to 4).** No code. Claude helps write the interview script, a one-page offer and a readiness checklist, then summarises interview notes into a decision.
- **Engine (weeks 5 to 8).** Test-first. You give Claude the regulation's method one process at a time. It writes failing tests from official worked examples, then the code to pass them. The engine lives in its own `cbam_engine/` package.
- **App skeleton (week 9).** Django project with organisations, roles, OTP login, row-level security and the audit log, plus tests that try to read across tenants.
- **Data capture (weeks 10 to 11).** Upload, LLM extraction into a fixed schema, and a confirm screen that shows the bill beside the extracted fields. Manual entry for logs and supplier data.
- **Checks and calculation (week 12).** Mass-balance and missing-evidence checks, then a run that calls the engine and stores the input hash and rule-set version.
- **Outputs (weeks 13 to 14).** Monitoring plan PDF, emissions report, evidence binder and the buyer's spreadsheet, plus expiring share links for the verifier and buyer.
- **Pilots (weeks 15 to 24).** Deploy to AWS Mumbai, onboard plants one at a time, fix what breaks, and log every verifier comment as a test or a product change.

Keep each Claude Code session to one step. Review every diff yourself and run the tests before merging. You must understand the engine code line by line, because you will defend it to a verifier.

## Running costs and pricing to test

Running the software is cheap. The real cost is people: onboarding plants and following up on missing data. The figures below are my estimates from typical cloud prices, not quotes, so check them in the AWS and Anthropic price calculators before relying on them.

| Item | Rough monthly cost, first 20 plants | Note |
|---|---|---|
| App server and worker (small EC2 or Fargate) | about $30 to $60 | One small instance is enough early on |
| Managed Postgres (small RDS) | about $30 to $50 | Add a replica later |
| S3 storage and backups | under $10 | Bills and PDFs are small |
| LLM bill reading | under $20 | Cents per document, a few hundred documents a month |
| Email, OTP SMS, error monitoring | about $20 to $40 | SMS cost depends on the provider |

**Pricing to test, not to announce.** ORF cites Rs 2.5 to 5 lakh a year in audit and reporting spend for large exporters ([ORF](https://www.orfonline.org/expert-speak/it-s-not-the-carbon-tax-it-s-the-paperwork)). Test three offers with the first 10 plants and see which they accept:
- A setup fee for the first monitoring plan and report, plus a yearly subscription per installation.
- A per-report price tied to each annual declaration.
- A consultant licence: a partner firm pays per client plant it manages.

Verification fees go to the verifier directly. Do not resell verification, because the verifier must stay independent of the preparer.

## Risks and open questions

| Risk | What it would do | How to handle it |
|---|---|---|
| EU rules change again | Features or the market shrink | Versioned rule sets. Also serve the UK CBAM and buyers' own carbon requests so one rule is not the whole business |
| Funded competitors (Sprih, Vishwa Carbon, CleanCarbon AI) | Price pressure, harder sales | Go deep in one or two clusters with local language and on-site help, where national players are thin |
| Calculation error in an issued report | Loss of trust, possible liability | Golden tests from official examples, a domain advisor's review, and liability limits in the contract |
| Plants lack meters or records | Data cannot be verified | A readiness check in onboarding, and a simple list of what to start recording now |
| Verifier capacity in India is scarce | Customers get stuck at the last step | Partner with two or three accredited verifiers early |
| Founder has no carbon accounting background | Credibility and errors | Recruit an advisor who has done EU ETS or CBAM work before the first paid report |
| India-EU trade deal changes treatment | Demand drops or shifts | Watch the negotiation and keep the product useful for buyers' wider carbon data requests |

**Open questions for customer discovery**
- How many EU-exporting MSMEs are in the first cluster you can visit, and who supplies their precursors?
- Are EU buyers asking for data now, and with what deadline?
- What do local consultants charge for a CBAM report today?
- Which accredited verifiers operate in India, and what do they need from a preparer?
- Would a plant pay before its buyer insists, or only after?
