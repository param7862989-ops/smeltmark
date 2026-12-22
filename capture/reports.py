"""The operator's emissions report and its summary: two PDFs made from a stored calculation.

Their contents are the templates in (EU) 2025/2547, Annex IV, points 1.1 and 1.2, and for steel
point 2. The section numbers printed in them are those templates'. Everything comes from the run and from
`details`, which are both stored, so a report can always be explained later."""

import hashlib
import os
import sys
import uuid
from decimal import Decimal

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.template.loader import render_to_string
from django.utils import translation
from django.utils.timezone import localtime

from cbam_engine import RULESETS, allocation
from cbam_engine.goods import category
from core import audit
from core.words import join, say

from . import emissions
from .forms import good_fields
from .models import (
    ITEMS,
    CalculationRun,
    EmissionsReport,
    GoodDetails,
    Installation,
    YearDetails,
)

ZERO = Decimal(0)
TO_CO2 = Decimal("3.664")

# A yes to any of these changes the calculation in a way the app can't do yet, so a report would
# be wrong. Better none than a wrong one.
CANNOT = {
    "outside_cbam": say(
        "The plant runs processes outside CBAM. Their fuel isn't recorded, so the "
        "plant's total emissions would be too low."
    ),
    "measured": say(
        "CO2 is measured continuously in a chimney. Smeltmark only calculates from fuel "
        "and material."
    ),
    "zero_rated": say(
        "Biomass or another zero-rated fuel is burned. Smeltmark can't record it yet."
    ),
    "heat": say(
        "Heat is bought, sold or shared between processes. Its emissions have to be divided "
        "up, and Smeltmark can't do that yet."
    ),
    "waste_gas": say(
        "Gas that can still burn is used, bought or sold. Its emissions have to be "
        "divided up, and Smeltmark can't do that yet."
    ),
    "co2_transfer": say(
        "CO2 is captured or sent to another plant. Smeltmark can't count that yet."
    ),
}
CANNOT_POWER = say(
    "Electricity comes from waste heat or a steam power plant, or some is sold. Its emissions "
    "have to be divided up, and Smeltmark can't do that yet."
)

PLANT_FIELDS = {
    "coordinates": say("the coordinates of the main chimney or furnace"),
    "unlocode": say("the UN/LOCODE"),
    "operator_registration": say("the company registration number"),
    "operator_address": say("the registered address"),
}


class NotReady(Exception):
    """The report can't be made yet; `missing(year)` says why."""


def latest(year: int) -> CalculationRun | None:
    return CalculationRun.objects.filter(year=year).first()


def goods_of(run) -> list[tuple[dict, dict]]:
    """Every (process, good) a calculation has tonnes of."""
    return [(p, g) for p in run.results["processes"] for g in p["goods"]]


# --- what is missing --------------------------------------------------------


def missing(year: int) -> dict[str, list[str]]:
    """What stands in the way of a report, by where it is settled."""
    found = {"emissions": _calculation(year), "plant": _plant(), "year": [], "cannot": []}
    if not found["emissions"]:
        run = latest(year)
        found["checks"], found["cannot"] = _codes(run)
        found["year"] = _goods(run)
    details = YearDetails.objects.filter(year=year).first() or YearDetails(year=year)
    asked, cannot = _answers(details)
    if not found["emissions"] and (details.own_power_mwh or 0) > _electricity(run):
        asked.append(
            say(
                "The plant made more electricity than the monthly data shows as used. Enter what it "
                "made there too, in the process that used it."
            )
        )
    found["year"] = asked + found["year"]
    found["cannot"] += cannot
    return {where: what for where, what in found.items() if what}


def _calculation(year) -> list[str]:
    run = latest(year)
    try:
        now = emissions.prepare(year)
    except emissions.Refused:
        return [say("%(year)s can't be calculated yet.", year=year)]
    if run is None:
        return [say("%(year)s hasn't been calculated yet.", year=year)]
    if not emissions.same(run, *now):
        return [
            say(
                "Something has changed since %(year)s was calculated. Calculate it again.",
                year=year,
            )
        ]
    return [
        say("The figure for %(name)s isn't final, because it leaves something out.", name=p["name"])
        for p in run.results["processes"]
        if p["left_out"] or p["too_low_from"]
    ]


def _plant() -> list[str]:
    plant = Installation.objects.first()
    if plant is None:
        return [say("The plant isn't set up yet.")]
    wanted = [text for name, text in PLANT_FIELDS.items() if not getattr(plant, name)]
    return [say("The plant page doesn't have %(text)s.", text=text) for text in wanted]


def _codes(run) -> tuple[list[str], list[str]]:
    unsplit = [p["name"] for p, g in goods_of(run) if not g["cn_code"]]
    outside = [
        g["cn_code"] for _, g in goods_of(run) if g["cn_code"] and not category(g["cn_code"])
    ]
    return (
        [say("Some steel made in %(name)s has no CN code.", name=name) for name in unsplit],
        [
            say(
                "CBAM doesn't cover CN %(code)s, so it can't be in the report.",
                code=emissions.format_cn(code),
            )
            for code in sorted(set(outside))
        ]
        + [
            say(
                "CN %(code)s isn't in the EU's list of steel codes, so it has no free allocation benchmark. Check all 8 digits.",
                code=emissions.format_cn(code),
            )
            for code in sorted(_unlisted(run) - set(outside))
        ],
    )


def _unlisted(run) -> set[str]:
    codes = {g["cn_code"] for _, g in goods_of(run) if g["cn_code"]}
    for p in run.results["processes"]:
        for line in p["lines"]:
            if line["good"]:
                codes.add(line["good"]["cn_code"])
    return {code for code in codes if not allocation.has_benchmark(code)}


def _electricity(run) -> Decimal:
    return sum((Decimal(p["electricity"]) for p in run.results["processes"]), ZERO)


def unanswered(details) -> tuple[list[str], list[str]]:
    """Questions about the plant nobody has answered, and answers the calculation can't handle. The
    monitoring plan needs the same ones."""
    questions = {name: YearDetails._meta.get_field(name).verbose_name for name in CANNOT}
    asked = [
        say("Not answered: %(question)s", question=say(q))
        for name, q in questions.items()
        if getattr(details, name) is None
    ]
    cannot = [why for name, why in CANNOT.items() if getattr(details, name)]
    if not details.own_power:
        asked.append(
            say(
                "Not answered: %(question)s",
                question=say(YearDetails._meta.get_field("own_power").verbose_name),
            )
        )
    elif details.own_power == YearDetails.OwnPower.OTHER:
        cannot.append(CANNOT_POWER)
    return asked, cannot


def _answers(details) -> tuple[list[str], list[str]]:
    asked, cannot = unanswered(details)
    no_amount = ("", YearDetails.OwnPower.NONE, YearDetails.OwnPower.OTHER)
    if details.own_power not in no_amount and details.own_power_mwh is None:
        asked.append(say("How much electricity the plant made in the year."))
    if not details.gaps.strip():
        asked.append(say("Data gaps and estimates. Write None if there were none."))
    return asked, cannot


def _goods(run) -> list[str]:
    stored = {(str(d.process_id), d.cn_code): d for d in GoodDetails.objects.filter(year=run.year)}
    scrap = scrap_per_tonne(run)
    found = []
    for p, g in goods_of(run):
        code = g["cn_code"]
        kind = category(code) if code else None
        if kind is None:
            continue
        details = stored.get((p["id"], code)) or GoodDetails()
        wanted = [name for name in good_fields(code) if name != "reducing_agent"]
        if not scrap[p["id"]]:
            wanted = [name for name in wanted if name != "pre_consumer"]
        empty = [name for name in wanted if getattr(details, name) is None]
        if kind.reducing_agent == "required" and not details.reducing_agent:
            empty.append("reducing_agent")
        if empty:
            names = [GoodDetails._meta.get_field(n).verbose_name.split(", in %")[0] for n in empty]
            found.append(
                say(
                    "CN %(code)s from %(process)s: %(names)s.",
                    code=emissions.format_cn(code),
                    process=p["name"],
                    names=join([say(n) for n in names]),
                )
            )
    return found


# --- what the report says ---------------------------------------------------


def scrap_per_tonne(run) -> dict[str, Decimal]:
    """Tonnes of scrap behind a tonne of each process's steel, by process id, counting what is in
    the plant's own steel that it used. Scrap in bought steel isn't known."""
    found = {}
    for p in run.results["processes"]:  # what a process uses comes before it
        scrap = Decimal(p["scrap"])
        for line in p["lines"]:
            if line["made_in"]:
                scrap += _tonnes(line) * found[line["made_in"]]
        found[p["id"]] = scrap / Decimal(p["output"])
    return found


def _tonnes(line) -> Decimal:
    return emissions.q(line["amount"], line["unit"]).to("t").value


def contents(run, details) -> dict:
    """Everything the report prints, worked out from what is stored and nothing else."""
    inputs = _inputs(run)
    scrap = scrap_per_tonne(run)
    processes = []
    for p in run.results["processes"]:
        lines = p["lines"]
        processes.append(
            {
                **p,
                "goods": sorted(
                    (
                        {
                            **g,
                            "category": category(g["cn_code"]).name,
                            "details": details["goods"].get(f"{p['id']}:{g['cn_code']}", {}),
                            "asks": good_fields(g["cn_code"]),
                            "scrap_per_tonne": scrap[p["id"]],
                            "allocation": details["allocation"]["goods"][
                                f"{p['id']}:{g['cn_code']}"
                            ],
                        }
                        for g in p["goods"]
                    ),
                    key=lambda g: -Decimal(g["output"]),
                ),
                "streams": [_stream(line, inputs) for line in lines if not _precursor(line)],
                "precursors": [
                    {**line, "tonnes": _tonnes(line)} for line in lines if _precursor(line)
                ],
                "precursor_emissions": Decimal(p["emissions"]) - Decimal(p["own_emissions"]),
                "analyses": [
                    {**r, "label": line["label"]}
                    for line in lines
                    for r in line.get("readings", [])
                ],
                "electricity_bought": bool(Decimal(p["electricity"])),
                "by_hand": [
                    e for e in entries_of(p) if not e["document"] and Decimal(e["quantity"])
                ],
            }
        )
    asked = {name for p in processes for g in p["goods"] for name in g["asks"]}
    references = {r for p in processes for s in p["streams"] for r in s["references"]}
    for p in processes:
        for line in p["precursors"]:
            references |= {r for r in line["references"] if not r.startswith("This maker's")}
    return {
        "run": run,
        "details": details,
        "processes": processes,
        "total": sum(Decimal(p["own_emissions"]) for p in processes),
        "fuels": _top((s for p in processes for s in p["streams"] if s["energy"]), "energy"),
        "materials": _top(
            (s for p in processes for s in p["streams"] if not s["energy"] and not s["leaves"]),
            "tonnes_co2",
        ),
        "bought": _bought(processes, details["allocation"]["bought"]),
        "own": _own(processes),
        "electricity": _electricity(run),
        "analyses": any(p["analyses"] for p in processes),
        "default_used": any(Decimal(p["default_share"]) for p in processes),
        "asks_carbon": "carbon" in asked,
        "sources": sorted(references),
    }


def _precursor(line) -> bool:
    return bool(line["good"] or line["made_in"])


def entries_of(p) -> list[dict]:
    """Each number once: sponge iron is in two lines, for its maker's emissions and its carbon."""
    every = [*p["output_entries"], *p["electricity_entries"]]
    every += [e for line in p["lines"] for e in line["entries"]]
    return list({e["id"]: e for e in every}.values())


def _inputs(run) -> dict[str, dict]:
    """What went into the engine, by its id there."""
    found = {}
    for step in run.inputs["steps"]:
        for group in ("fuels", "carbonates", "carbon"):
            found |= {i["id"]: i for i in step["production"][group]}
    return found


def _stream(line, inputs) -> dict:
    """One source stream with its activity data and calculation factors."""
    ids = [e["id"] + (emissions.CARBON if line["carbon"] else "") for e in line["entries"]]
    used = [inputs[i] for i in ids]
    first, tonnes, energy, factors = used[0], None, ZERO, []
    if "ncv" in first:
        per = first["ncv"]["unit"].split("/")[1]
        amount = sum(
            emissions.q(i["amount"]["value"], i["amount"]["unit"]).to(per).value for i in used
        )
        ncv = emissions.q(first["ncv"]["value"], first["ncv"]["unit"]).to(f"TJ/{per}").value
        energy = amount * ncv
        if per != line["unit"]:
            tonnes = amount
        factors = [
            ("Net calorific value", Decimal(first["ncv"]["value"]), first["ncv"]["unit"]),
            (
                "Emission factor",
                Decimal(first["emission_factor"]["value"]),
                "t CO2/TJ",
            ),
            ("Oxidation factor", Decimal(first["oxidation_factor"]), ""),
        ]
    elif "content" in first:
        mass = sum(emissions.q(i["mass"]["value"], i["mass"]["unit"]).to("t").value for i in used)
        carbon = abs(Decimal(line["emissions"])) / TO_CO2 / mass
        label = "Carbon content"
        if len({Decimal(i["content"]) for i in used}) > 1:
            label += ", average"
        else:
            carbon = Decimal(first["content"])
        factors = [(label, carbon * 100, "%"), ("CO2 per tonne of carbon", TO_CO2, "t")]
    else:
        factors = [
            ("Emission factor", Decimal(first["emission_factor"]["value"]), "t CO2/t"),
            ("Conversion factor", Decimal(1), ""),
        ]
    return {
        **line,
        "converted": tonnes,
        "factors": factors,
        "energy": energy,
        "tonnes_co2": Decimal(line["emissions"]),
    }


def _top(streams, by) -> list[dict]:
    """The five most important: Annex IV, point 1.1(2)(d) and (e)."""
    found = {}
    for s in streams:
        row = found.setdefault(s["item"], {"label": ITEMS[s["item"]].label, "value": ZERO})
        row["value"] += s[by]
    return sorted(found.values(), key=lambda row: -row["value"])[:5]


def _bought(processes, allocated) -> list[dict]:
    """Points 20 to 25 and 28: each bought precursor by CN code, then by maker."""
    codes = {}
    for p in processes:
        for line in p["precursors"]:
            if not (good := line["good"]):
                continue
            row = codes.setdefault(
                good["cn_code"],
                {"cn_code": good["cn_code"], "label": line["label"], "tonnes": ZERO, "by": {}}
                | {"makers": {}, "counted_at": line["rate"]},
            )
            row["tonnes"] += line["tonnes"]
            row["by"][p["name"]] = row["by"].get(p["name"], ZERO) + line["tonnes"]
            maker = row["makers"].setdefault(
                (good["maker"], good["plant"]),
                {**good, "tonnes": ZERO, "basis": line["basis"]},
            )
            maker["tonnes"] += line["tonnes"]
    return [
        {
            **row,
            "allocation": allocated[row["cn_code"]],
            "makers": list(row["makers"].values()),
            "by": list(row["by"].items()),
        }
        for _, row in sorted(codes.items())
    ]


def _own(processes) -> list[dict]:
    """Points 18, 19 and 27: what one process made and another used."""
    rows, made = {}, {p["id"]: p for p in processes}
    for p in processes:
        for line in p["precursors"]:
            if line["made_in"]:
                key = (line["made_in"], line["item"], p["name"])
                row = rows.setdefault(
                    key,
                    {
                        "label": line["label"],
                        "made_in": made[line["made_in"]]["name"],
                        "cn_codes": made[line["made_in"]]["cn_codes"],
                        "used_in": p["name"],
                        "tonnes": ZERO,
                        "rate": line["rate"],
                    },
                )
                row["tonnes"] += line["tonnes"]
    return list(rows.values())


# --- making it --------------------------------------------------------------


def _details(org, run) -> dict:
    """What is in the report but not in the calculation, as it stands now."""
    year = YearDetails.objects.get(year=run.year)
    goods = {
        f"{d.process_id}:{d.cn_code}": d.facts() for d in GoodDetails.objects.filter(year=run.year)
    }
    plant = Installation.objects.get()
    more = {"eu_file": plant.eu_file()} if plant.eu_file() else {}  # see eu_template.py
    return more | {
        "operator": org.name,
        "plant": plant.identity(),
        "year": year.facts() | {"own_power_text": year.get_own_power_display()},
        "goods": goods,
        "allocation": _allocation(run, goods),
    }


def _allocation(run, details) -> dict:
    """The free allocation behind each good and each bought material, in text."""
    processes = []
    for p in run.results["processes"]:
        bought, own = [], []
        for line in filter(_precursor, p["lines"]):
            if good := line["good"]:
                verified = good["free_allocation"]
                bought.append(
                    allocation.Bought(
                        good["cn_code"],
                        good["country_code"],
                        _tonnes(line),
                        Decimal(verified) if verified else None,
                    )
                )
            else:
                own.append((line["made_in"], _tonnes(line)))
        goods = [
            allocation.Good(
                g["cn_code"],
                Decimal(g["output"]),
                _alloys(details.get(f"{p['id']}:{g['cn_code']}", {})),
            )
            for g in p["goods"]
        ]
        processes.append(allocation.Process(p["id"], tuple(goods), tuple(bought), tuple(own)))
    rules = allocation.EU_2025_2620_V1
    goods, bought = allocation.allocate(processes, run.year, RULESETS[run.ruleset], rules)
    return {
        "version": rules.version,
        "cbam_factor": str(rules.cbam_factors[run.year]),
        "correction": str(rules.correction),
        "goods": {
            f"{pid}:{code}": {
                "benchmark": str(a.benchmark.value),
                "route": a.benchmark.route,
                "process": f"{a.process:f}",
                "precursors": f"{a.precursors:f}",
                "total": f"{a.total:f}",
            }
            for (pid, code), a in goods.items()
        },
        "bought": {code: f"{value:f}" for code, value in bought.items()},
    }


def _alloys(details) -> Decimal:
    names = ("manganese", "chromium", "nickel", "other_alloys")
    return sum((Decimal(details.get(n) or 0) for n in names), ZERO)


def is_current(report, org) -> bool:
    """Whether a new version would say the same."""
    run = latest(report.year)
    return report.run_id == run.id and report.details == _details(org, run)


def make(org, user, year: int) -> tuple[EmissionsReport, bool]:
    """Make the report and store it. If nothing has changed, the last version is the answer; the
    second value says whether a new one was made."""
    if missing(year):
        raise NotReady
    run = latest(year)
    details = _details(org, run)
    last = EmissionsReport.objects.filter(year=year).first()
    if last and is_current(last, org):
        return last, False
    report = EmissionsReport(
        id=uuid.uuid4(),
        organisation=org,
        run=run,
        year=year,
        version=last.version + 1 if last else 1,
        draft=not run.whole_year,
        details=details,
        made_by=user,
    )
    full = pdf(_html(report, "capture/operator_report.html"))
    summary = pdf(_html(report, "capture/operator_summary.html"))
    report.sha256, report.summary_sha256 = fingerprint(full), fingerprint(summary)
    if not store(
        report,
        {"file": full, "summary_file": summary},
        "report.make",
        report=str(report.id),
        run=str(run.id),
        draft=report.draft,
        sha256=report.sha256,
        summary_sha256=report.summary_sha256,
    ):
        return EmissionsReport.objects.filter(year=year).first(), False
    return report, True


def fingerprint(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def store(row, files: dict[str, bytes], event: str, **details) -> bool:
    """Save a new version with its PDFs, by field name. False if someone else made this version a
    moment ago. A file is never left behind without its row."""
    org, saved = row.organisation, []
    try:
        for field, data in files.items():
            ending = "" if field == "file" else f"-{field.removesuffix('_file')}"
            name = f"{org.id}/reports/{row.id}{ending}.pdf"
            saved.append(default_storage.save(name, ContentFile(data)))
            setattr(row, field, saved[-1])
        with transaction.atomic():
            row.save(force_insert=True)
            audit.record(org, row.made_by, event, target=str(row), **details)
    except Exception as e:
        for path in saved:
            default_storage.delete(path)
        if isinstance(e, IntegrityError):
            return False
        raise
    return True


def in_english(template: str, context: dict) -> str:
    """A page of a PDF. It is in English whatever language its maker reads: (EU) 2025/2547, Articles
    5(6) and 10(4)."""
    with translation.override("en"):
        return render_to_string(template, context)


def _html(report, template) -> str:
    return in_english(
        template,
        {
            **contents(report.run, report.details),
            "report": report,
            "made_on": localtime(),
            "plant": report.details["plant"],
            "answers": report.details["year"],
        },
    )


def pdf(html: str) -> bytes:
    if sys.platform == "darwin":  # where Homebrew puts Pango, which Python doesn't look in
        os.environ.setdefault("DYLD_FALLBACK_LIBRARY_PATH", "/opt/homebrew/lib:/usr/local/lib")
    from weasyprint import HTML  # loads system libraries, so only when a report is made

    import core

    static = os.path.join(os.path.dirname(core.__file__), "static", "core", "")
    return HTML(string=html, base_url=static).write_pdf(pdf_tags=True)
