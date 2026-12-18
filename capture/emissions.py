"""A year's emissions for the whole plant: gather the confirmed numbers, have the engine work them
out, and store the run. The arithmetic is all in `cbam_engine`."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from django.db import transaction

from cbam_engine import (
    EU_2025_2547_V2,
    IN_2026_V1,
    Circular,
    OwnPrecursor,
    Precursor,
    Production,
    Step,
    calculate_plant,
    default_value,
    q,
    standard_fuel,
)
from cbam_engine.defaults import EXEMPT
from core import audit

from . import checks
from .models import ITEMS, ActivityRecord, CalculationRun, Process, SupplierFigures, format_cn

RULESET, FACTORS = EU_2025_2547_V2, IN_2026_V1

# (EU) 2025/2547, Annex I, points 3.14.2 and 3.15.2 (system boundaries), counts these too. Nothing records them yet, so a process that has them comes out too low.
LEFT_OUT = {
    Process.Route.INDUCTION_FURNACE: "the carbon in scrap, iron and alloys, and any limestone or "
    "other carbonates",
    Process.Route.ELECTRIC_ARC_FURNACE: "the carbon in scrap, iron and alloys, the electrodes, and "
    "any limestone or other carbonates",
    Process.Route.SPONGE_IRON: "limestone, dolomite and other carbonates",
    Process.Route.OTHER: "anything that gives off CO2 without being a fuel, such as carbonates",
}


@dataclass
class Basis:
    """Where the emissions of one entry come from, in words a verifier can follow."""

    text: str
    references: tuple[str, ...] = ()
    document: str = ""  # the verification report


@dataclass
class Plan:
    """A year's numbers, ready for the engine."""

    through: date | None
    steps: list[Step] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # why they can't be calculated
    processes: dict[str, Process] = field(default_factory=dict)
    entries: dict[str, list[ActivityRecord]] = field(default_factory=dict)  # by process id
    basis: dict[str, Basis] = field(default_factory=dict)  # by entry id


def gather(year: int) -> Plan:
    """Everything recorded in the months that are over. The current month's bills are still
    coming, and fuel without its steel would push the figure up."""
    finished = checks.finished_months(year)
    if not finished:
        return Plan(None, problems=[f"No month of {year} is over yet."])
    plan = Plan(finished[-1])
    entries = (
        ActivityRecord.objects.filter(month__in=finished, quantity__gt=0)
        .select_related("process", "document", "good", "made_in")
        .order_by("month", "id")
    )
    for e in entries:
        plan.entries.setdefault(str(e.process_id), []).append(e)
    figures = {f.good_id: f for f in SupplierFigures.objects.filter(year=year)}
    for process in Process.objects.all():
        _add(plan, process, figures, year)
    made = {s.production.id for s in plan.steps}
    for s in plan.steps:
        for other in {o.made_in for o in s.own} - made:
            plan.problems.append(
                f"{plan.processes[s.production.id]} used something made in "
                f"{Process.objects.get(pk=other)}, which has no steel made recorded."
            )
    if not plan.steps and not plan.problems:
        plan.problems.append(f"No steel made is recorded for {year} yet.")
    return plan


def _add(plan, process, figures, year) -> None:
    entries = plan.entries.get(str(process.pk), [])
    made = [e for e in entries if e.item == "output"]
    burned = [e for e in entries if e.kind == "fuel_invoice"]
    carried = [e for e in entries if ITEMS[e.item].cn]
    if not made:
        if burned or carried:
            plan.problems.append(
                f"{process} used fuel or material in {year} but made no steel, so there is "
                "nothing to share its emissions over."
            )
        return
    if any(RULESET.counts_indirect(code) for code in process.cn_codes):
        plan.problems.append(
            f"{process} makes iron ore pellets or sinter, which also count electricity. "
            "Smeltmark can't calculate those yet."
        )
    fuels = []
    for e in burned:
        fuels.append(standard_fuel(str(e.pk), e.item, q(e.quantity, e.unit), FACTORS))
        sources = FACTORS.fuels[e.item].sources
        plan.basis[str(e.pk)] = Basis("Standard factor for this fuel", sources)
    bought, own = [], []
    for e in carried:
        if e.made_in:
            own.append(OwnPrecursor(str(e.pk), q(e.quantity, e.unit), str(e.made_in_id)))
            plan.basis[str(e.pk)] = Basis(f"Worked out for {e.made_in} on this page")
            continue
        try:
            direct, verified, basis = _per_tonne(e.good, figures.get(e.good_id), year)
        except ValueError:
            problem = (
                f"The EU lists no default value for {e.good}. Check its CN code, "
                f"{e.good.cn_code_display}."
            )
            if problem not in plan.problems:
                plan.problems.append(problem)
            continue
        plan.basis[str(e.pk)] = basis
        # Electricity doesn't count for steel or for anything it is made from, so the indirect
        # part is left at zero here and shown nowhere.
        mass, none = q(e.quantity, e.unit), q(0, "tCO2/t")
        bought.append(Precursor(str(e.pk), mass, direct, none, verified, e.good.cn_code))
    output = q(sum(q(e.quantity, e.unit).to("t").value for e in made), "t")
    production = Production(
        str(process.pk), process.cn_codes[0], output, tuple(fuels), (), tuple(bought)
    )
    plan.steps.append(Step(production, tuple(own)))
    plan.processes[str(process.pk)] = process


def _per_tonne(good, figures, year):
    """What a bought material counts at: zero from an exempt country whatever its report says,
    then its maker's verified figures, then the EU default value."""
    if good.country in EXEMPT:
        return (
            q(0, "tCO2/t"),
            True,
            Basis(
                f"Made in {good.get_country_display()}, so it counts as zero",
                ("(EU) 2025/2547, Annex III, point B",),
            ),
        )
    if figures:
        basis = Basis(
            f"{good.maker}'s {year} figures, verified by {figures.verifier}",
            ("(EU) 2025/2547, Annex II, point A.1(4)",),
            str(figures.document_id),
        )
        return q(figures.direct, "tCO2/t"), True, basis
    default = default_value(good.cn_code, good.country, year, RULESET)
    origin = "other countries" if default.country == "other" else good.get_country_display()
    source = (
        f"(EU) 2026/1740: {default.listed.value:f} for CN {default.cn_code}, "
        f"plus the {RULESET.mark_up(year):.0%} mark-up for {year}"
    )
    basis = Basis(
        f"EU default value for {origin}, because there are no verified figures for {year}",
        (source,),
    )
    return default.value, False, basis


# --- running ----------------------------------------------------------------


class Refused(Exception):
    """The year can't be calculated. The reasons are in `problems`."""

    def __init__(self, problems):
        self.problems = problems


def prepare(year: int):
    """The plan and the engine's answer for a year as it stands now, stored nowhere."""
    if blocking := [f.title for f in checks.run(year) if f.must_fix]:
        raise Refused(blocking)
    plan = gather(year)
    if plan.problems:
        raise Refused(plan.problems)
    try:
        return plan, calculate_plant(plan.steps, RULESET)
    except Circular:
        raise Refused(
            ["Two processes each use what the other made, so neither can be worked out first."]
        ) from None


def calculate(org, user, year: int) -> tuple[CalculationRun, bool]:
    """Calculate a year and store it. If nothing has changed since the last run, that run is the
    answer; the second value says whether a new one was made."""
    plan, answer = prepare(year)
    last = CalculationRun.objects.filter(year=year).first()
    if last and same(last, plan, answer):
        return last, False
    with transaction.atomic():
        run = CalculationRun.objects.create(
            organisation=org,
            year=year,
            through=plan.through,
            ruleset=answer.ruleset_version,
            factors=FACTORS.version,
            input_hash=answer.input_hash,
            inputs=answer.inputs,
            results=_results(plan, answer),
            calculated_by=user,
        )
        audit.record(
            org,
            user,
            "emissions.calculate",
            target=str(run),
            run=str(run.id),
            through=f"{run.through:%Y-%m}",
            ruleset=run.ruleset,
            factors=run.factors,
            input_hash=run.input_hash,
            per_tonne={p["name"]: p["per_tonne"] for p in run.results["processes"]},
        )
    return run, True


def same(run, plan, answer) -> bool:
    """Whether a stored run used exactly these numbers."""
    return (run.input_hash, run.through, run.factors) == (
        answer.input_hash,
        plan.through,
        FACTORS.version,
    )


# --- what is stored for the page --------------------------------------------


def _results(plan, answer) -> dict:
    """Everything the page shows, in text, so it stays as it was even when entries are later
    changed or removed. Numbers are exact; only the page rounds."""
    processes = {}
    for pid, result in answer.results.items():  # what a process uses comes before it
        processes[pid] = _process(plan, answer, pid, result)
        used = {processes[str(e.made_in_id)]["id"] for e in plan.entries[pid] if e.made_in_id}
        processes[pid]["too_low_from"] = [
            p["name"] for p in processes.values() if p["id"] in used and _too_low(p)
        ]
    return {"processes": list(processes.values())}


def _too_low(process) -> bool:
    return bool(process["left_out"] or process["too_low_from"])


def _process(plan, answer, pid, result) -> dict:
    process, entries = plan.processes[pid], plan.entries[pid]
    total = result.direct.quantity.value + result.precursor_direct.quantity.value
    groups = defaultdict(list)
    for e in entries:
        if str(e.pk) in answer.emissions:
            groups[(e.item, e.unit, e.good_id, e.made_in_id)].append(e)
    order = list(ITEMS)
    lines = [
        _line(plan, answer, groups[key], total)
        for key in sorted(groups, key=lambda k: (order.index(k[0]), str(k[1:])))
    ]
    made = [e for e in entries if e.item == "output"]
    return {
        "id": pid,
        "name": process.name,
        "cn_codes": process.cn_codes_display,
        "output": _digits(sum(q(e.quantity, e.unit).to("t").value for e in made)),
        "output_entries": [_entry(e) for e in made],
        "emissions": _digits(total),
        "per_tonne": _digits(result.see_total.quantity.value),
        "default_share": _digits(answer.default_share[pid]),
        "left_out": LEFT_OUT.get(process.route, ""),
        "lines": lines,
    }


def _line(plan, answer, entries, total) -> dict:
    """One fuel, or one material from one maker, over the year."""
    first = entries[0]
    key = str(first.pk)
    amount = sum(e.quantity for e in entries)
    emissions = sum(answer.emissions[str(e.pk)].quantity.value for e in entries)
    basis, rate, per = plan.basis[key], emissions / amount, first.unit
    if counted := answer.per_tonne.get(key):
        rate, per = counted.value, "t"
    references = list(basis.references)
    own_rate = _own_rate(plan, key)
    if counted and own_rate is not None and own_rate != counted.value:
        references.append(
            f"This maker's is {own_rate.normalize():f}. Makers of CN "
            f"{format_cn(first.good.cn_code)} are averaged by weight: "
            "(EU) 2025/2547, Article 14(2)"
        )
    return {
        "kind": ITEMS["output"].kind if first.made_in_id else first.kind,
        "label": first.get_item_display(),
        "maker": str(first.made_in or (first.good.made_by if first.good else "")),
        "amount": _digits(amount),
        "unit": first.unit,
        "rate": _digits(rate),
        "per": per,
        "emissions": _digits(emissions),
        "share": _digits(emissions / total if total else Decimal(0)),
        "basis": basis.text,
        "references": references,
        "report": basis.document,
        "entries": [_entry(e) for e in entries],
    }


def _own_rate(plan, entry_id) -> Decimal | None:
    """What a bought material's own maker would count at, before averaging."""
    for s in plan.steps:
        for p in s.production.precursors:
            if p.id == entry_id:
                return p.see_direct.value
    return None


def _digits(value: Decimal) -> str:
    """0E+6 -> 0"""
    return f"{value.normalize():f}"


def _entry(e) -> dict:
    return {
        "id": str(e.pk),
        "month": e.month.isoformat(),
        "quantity": _digits(e.quantity),
        "unit": e.unit,
        "document": str(e.document_id) if e.document_id else "",
        "name": str(e.document) if e.document_id else "",
        "note": e.note,
    }
