"""The evidence binder: one ZIP with everything a verifier starts from.

No EU text names such a binder. What goes in follows the list of what a verifier shall receive, in
(EU) 2025/2551, Annex II, point 2.3, and its index does what points 2.7 and 2.9 have the verifier do:
trace every reported number back to its source. (EU) 2025/2547, Annex II, point A.2(4) has the plant
keep those sources."""

import hashlib
import os
import uuid
import zipfile
from decimal import Decimal

from django.db.models import Q
from django.utils.timezone import localtime

from cbam_engine.calc import canonical
from core.words import say

from . import checks, monitoring, reports
from .documents import EXTENSIONS
from .models import (
    ActivityRecord,
    CarbonReading,
    EmissionsReport,
    EvidenceBinder,
    MonitoringPlan,
    SourceDocument,
    SupplierFigures,
)

INDEX = "1 Evidence index.pdf"
REPORT = "2 Emissions report.pdf"
SUMMARY = "3 Summary emissions report.pdf"
PLAN = "4 Monitoring plan.pdf"
INPUTS = "5 Numbers used.json"

FIRST_VERIFIED = 2026  # (EU) 2025/2546, Article 7


class NotReady(Exception):
    """The binder can't be made yet; `missing(org, year)` says why."""


class Damaged(Exception):
    """A stored file is gone or isn't what was stored. The message is written for the user."""


# --- what it needs ----------------------------------------------------------


def report_of(year: int) -> EmissionsReport | None:
    return EmissionsReport.objects.filter(year=year).select_related("run").first()


def plan_of(year: int) -> MonitoringPlan | None:
    return MonitoringPlan.objects.filter(year=year).first()


def missing(org, year: int) -> dict[str, str]:
    """Why a binder can't be made, by where it is settled."""
    found, report = {}, report_of(year)
    if reports.missing(year) or not report or not reports.is_current(report, org):
        found["report"] = say("Make the emissions report first.")
        if report:
            found["report"] = say("The emissions report no longer matches what is recorded.")
    if problem := plan_problem(org, year):
        found["plan"] = problem
    return found


def plan_problem(org, year: int) -> str:
    plan = plan_of(year)
    if plan is None:
        return say("There is no monitoring plan for %(year)s yet.", year=year)
    if monitoring.missing(year) or not monitoring.is_current(plan, org):
        return say(
            "The monitoring plan for %(year)s no longer matches what is recorded.", year=year
        )
    return ""


# --- what is in it ----------------------------------------------------------


def contents(report, plan, last=None) -> dict:
    """What the binder holds that its report and plan don't say: the documents, and who confirmed
    each number. Only right while the report is current, because it reads the live entries.

    A document keeps the number it had in the `last` binder, so a verifier's notes stay right."""
    run = report.run
    entries = {e["id"]: e for p in run.results["processes"] for e in reports.entries_of(p)}
    readings = {
        r["id"]: r
        for p in run.results["processes"]
        for line in p["lines"]
        for r in line.get("readings", [])
    }
    verified = {line["report"] for p in run.results["processes"] for line in p["lines"]} - {""}
    figures = [
        {
            "maker": f.good.made_by,
            "item": f.good.get_item_display(),
            "cn_code": f.good.cn_code,
            "direct": f.facts()["direct"],
            "free_allocation": f.facts()["free_allocation"],
            "verifier": f.verifier,
            "document": str(f.document_id),
            **_confirmed(f),
        }
        for f in SupplierFigures.objects.filter(year=report.year, document__in=verified)
        .select_related("good", "confirmed_by")
        .order_by("good__cn_code", "good__maker", "good__plant")
    ]
    zeros = [
        {
            "process": e.process.name,
            "item": e.get_item_display(),
            "month": e.month.isoformat(),
            "note": e.note,
            "document": str(e.document_id) if e.document_id else "",
            **_confirmed(e),
        }
        for e in ActivityRecord.objects.filter(
            month__in=[m for m in checks.finished_months(report.year) if m <= run.through],
            quantity=0,
        )
        .select_related("process", "confirmed_by")
        .order_by("month", "process__name", "item", "id")
    ]
    used = [row["document"] for row in (*entries.values(), *readings.values(), *figures, *zeros)]
    return {
        "documents": _documents([d for d in used if d], last),
        "entries": _who(ActivityRecord, entries),
        "readings": _who(CarbonReading, readings),
        "figures": figures,
        "zeros": zeros,
    }


def _confirmed(row) -> dict:
    return {"by": row.confirmed_by.email, "at": row.confirmed_at.isoformat()}


def _who(model, ids) -> dict[str, dict]:
    rows = model.objects.filter(pk__in=ids).select_related("confirmed_by")
    return {str(row.pk): _confirmed(row) for row in rows}


def _documents(used: list[str], last) -> list[dict]:
    """Every document a number came from, and the other evidence, in the order of their numbers."""
    kinds = list(SourceDocument.Kind)
    found = SourceDocument.objects.filter(
        Q(pk__in=used) | Q(kind=SourceDocument.Kind.EVIDENCE, replaced_by=None, withdrawal=None)
    )
    rows = sorted(
        found.select_related("uploaded_by"),
        key=lambda d: (kinds.index(d.kind), d.uploaded_at, str(d.pk)),
    )
    numbers = {d["id"]: d["number"] for d in last.details["documents"]} if last else {}
    highest = last.details["highest"] if last else 0
    documents = []
    for d in rows:
        if (number := numbers.get(str(d.pk))) is None:
            number = highest = highest + 1
        documents.append(
            {
                "id": str(d.pk),
                "number": number,
                "file": f"documents/{_file_name(number, d)}",
                "name": d.original_name,
                "kind": d.get_kind_display(),
                "evidence": d.kind == SourceDocument.Kind.EVIDENCE,
                "version": d.version,
                "pages": d.pages,
                "size": d.size,
                "sha256": d.sha256,
                "numbers": used.count(str(d.pk)),
                "by": d.uploaded_by.email,
                "at": d.uploaded_at.isoformat(),
            }
        )
    return sorted(documents, key=lambda d: d["number"])


def _file_name(number: int, doc) -> str:
    """A name every computer accepts. The user chose the original, so nothing in it is trusted; the
    ending comes from what the file really is."""
    stem = os.path.splitext(doc.original_name)[0]
    stem = "".join("_" if c in '<>:"/\\|?*' else c for c in stem if c.isprintable())
    stem = stem[:80].strip(" .") or "document"
    return f"{number:03} {stem}{EXTENSIONS[doc.content_type]}"


# --- making it --------------------------------------------------------------


def is_current(binder, report, plan) -> bool:
    """Whether a new version would say the same. Only call it if nothing is missing."""
    return (binder.report_id, binder.plan_id) == (report.pk, plan.pk) and (
        binder.details == _details(report, plan, binder)
    )


def _details(report, plan, last) -> dict:
    found = contents(report, plan, last)
    numbers = [d["number"] for d in found["documents"]]
    # The highest number ever given, so a number is never used for another document.
    return found | {"highest": max([last.details["highest"] if last else 0, *numbers])}


def make(org, user, year: int) -> tuple[EvidenceBinder, bool]:
    """Make the binder and store its index. If nothing has changed, the last version is the answer;
    the second value says whether a new one was made."""
    if missing(org, year):
        raise NotReady
    report, plan = report_of(year), plan_of(year)
    last = EvidenceBinder.objects.filter(year=year).first()
    if last and is_current(last, report, plan):
        return last, False
    binder = EvidenceBinder(
        id=uuid.uuid4(),
        organisation=org,
        year=year,
        version=last.version + 1 if last else 1,
        report=report,
        plan=plan,
        details=_details(report, plan, last),
        made_by=user,
    )
    data = reports.pdf(html(binder))
    binder.sha256 = reports.fingerprint(data)
    if not reports.store(
        binder,
        {"file": data},
        "binder.make",
        binder=str(binder.id),
        report=str(report.id),
        plan=str(plan.id),
        documents=len(binder.details["documents"]),
        sha256=binder.sha256,
    ):
        return EvidenceBinder.objects.filter(year=year).first(), False
    return binder, True


def html(binder) -> str:
    report, details = binder.report, binder.details
    told = reports.contents(report.run, report.details)
    by_id = {d["id"]: d for d in details["documents"]}
    processes = [_trace(p, details, by_id) for p in told["processes"]]
    rows = [e for p in processes for g in p["groups"] for e in g["entries"]]
    return reports.in_english(
        "capture/evidence_index.html",
        {
            "report": binder,  # the name the shared style uses
            "run": report.run,
            "emissions_report": report,
            "plan": binder.plan,
            "details": report.details,
            "plant": report.details["plant"],
            "made_on": localtime(),
            "processes": processes,
            "numbers": len(rows),
            "by_hand": sum(not e["document"] for e in rows),
            "documents": details["documents"],
            "evidence": [d for d in details["documents"] if d["evidence"]],
            "figures": [{**f, "document": by_id[f["document"]]} for f in details["figures"]],
            "zeros": [{**z, "document": by_id.get(z["document"])} for z in details["zeros"]],
            "averaged": [b for b in told["bought"] if len(b["makers"]) > 1],
            "bought": told["bought"],
            "analyses": told["analyses"],
            "first_verified": binder.year == FIRST_VERIFIED,
            "files": {
                "report": REPORT,
                "summary": SUMMARY,
                "plan": PLAN,
                "inputs": INPUTS,
            },
        },
    )


def _trace(p, details, by_id) -> dict:
    """One process: each total the report gives, and the confirmed numbers it is the sum of."""

    def rows(entries):
        return [
            {**e, "document": by_id.get(e["document"]), **details["entries"][e["id"]]}
            for e in entries
        ]

    groups = [
        {
            "label": "Steel made",
            "kind": "production_log",
            "total": p["output"],
            "unit": "t",
            "entries": rows(p["output_entries"]),
        }
    ]
    seen = {e["id"] for e in p["output_entries"]}
    for line in p["lines"]:
        # Sponge iron is in two lines, for its maker's emissions and its carbon. Once is enough.
        if new := [e for e in line["entries"] if e["id"] not in seen]:
            seen |= {e["id"] for e in new}
            groups.append(
                {
                    "label": new[0]["item"],
                    "maker": line["maker"],
                    "kind": line["kind"],
                    "total": f"{sum(Decimal(e['quantity']) for e in new):f}",
                    "unit": line["unit"],
                    "entries": rows(new),
                }
            )
    if p["electricity_entries"]:
        groups.append(
            {
                "label": "Electricity",
                "kind": "electricity_bill",
                "total": p["electricity"],
                "unit": "MWh",
                "entries": rows(p["electricity_entries"]),
            }
        )
    readings = {r["id"]: r for r in p["analyses"]}
    return {
        "name": p["name"],
        "route": p["route"],
        "several_codes": len(p["goods"]) > 1,
        "groups": groups,
        "readings": [
            {**r, "document": by_id[r["document"]], **details["readings"][id]}
            for id, r in readings.items()
        ],
    }


# --- handing it over --------------------------------------------------------


def pack(binder, out) -> None:
    """Write the ZIP to the file `out`. Every file is checked against its fingerprint on the way, so
    a damaged one never reaches a verifier."""
    report, when = binder.report, localtime(binder.made_at).timetuple()[:6]
    stored = SourceDocument.objects.in_bulk([d["id"] for d in binder.details["documents"]])
    stored = {str(id): doc.file for id, doc in stored.items()}
    files = [
        (INDEX, binder.file, binder.sha256),
        (REPORT, report.file, report.sha256),
        (SUMMARY, report.summary_file, report.summary_sha256),
        (PLAN, binder.plan.file, binder.plan.sha256),
        *((d["file"], stored[d["id"]], d["sha256"]) for d in binder.details["documents"]),
    ]
    with zipfile.ZipFile(out, "w") as archive:  # not compressed: PDFs and photos already are
        for name, file, sha256 in files:
            digest = hashlib.sha256()
            try:
                with file.open("rb"), _member(archive, name, when) as target:
                    for chunk in file.chunks():
                        digest.update(chunk)
                        target.write(chunk)
            except FileNotFoundError as e:
                raise Damaged(say("%(name)s is missing from the store.", name=name)) from e
            if digest.hexdigest() != sha256:
                raise Damaged(
                    say("%(name)s isn't the file that was added. It has been damaged.", name=name)
                )
        with _member(archive, INPUTS, when) as target:
            target.write(canonical(report.run.inputs))


def _member(archive, name, when):
    # Sizes over 4 GB aren't possible: an upload is at most 20 MB.
    return archive.open(zipfile.ZipInfo(name, when), "w")
