"""A year's emissions for the whole plant: gather the confirmed numbers, have the engine work them
out, and store the run. The arithmetic is all in `cbam_engine`."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from django.db import transaction

from cbam_engine import (
    EU_2025_2547_V2,
    IN_2026_V2,
    Carbon,
    Circular,
    OwnPrecursor,
    Precursor,
    Production,
    Step,
    calculate_plant,
    default_value,
    measured_carbon,
    q,
    standard_carbon,
    standard_carbonate,
    standard_fuel,
)
from cbam_engine.defaults import EXEMPT
from cbam_engine.factors import TABLE_3, TABLE_5
from core import audit
from core.words import say, stored

from . import checks
from .models import (
    ADDED_CARBON,
    ALLOYS,
    CARBONATES,
    ITEMS,
    ActivityRecord,
    CalculationRun,
    CarbonReading,
    Process,
    SupplierFigures,
    format_cn,
)

RULESET, FACTORS = EU_2025_2547_V2, IN_2026_V2

# An entry can bring emissions in two ways: sponge iron carries its maker's, and the carbon in it
# burns off here. This marks the second one's id.
CARBON = ":carbon"
ZERO = Decimal(0)


# Kept in a calculation in English and put into the reader's language on the page.
WORKED_OUT = stored("Worked out for %(process)s on this page")
ZERO_FROM = stored("Made in %(country)s, so it counts as zero")
MAKERS_OWN = stored("%(maker)s's %(year)s figures, verified by %(verifier)s")
EU_DEFAULT = stored(
    "EU default value for %(country)s, because there are no verified figures for %(year)s"
)
CARBON_IN = stored("Carbon in %(item)s")
AVERAGED = stored(
    "This maker's is %(rate)s. Makers of CN %(code)s are averaged by weight: "
    "(EU) 2025/2547, Article 14(2)"
)
KEPT = (  # the same, without anything filled in
    say("Standard factor for this fuel"),
    say("Counted as pure rock"),
    say("Standard carbon content"),
    say("Carbon content from laboratory analyses"),
    say("Carbon content from the supplier's test certificate"),
    say("Carbon that stayed in what was made"),
    say("other countries"),
    say("coal"),
)


@dataclass
class Basis:
    """Where the emissions of one entry come from, in words a verifier can follow."""

    text: str
    references: tuple[str, ...] = ()
    document: str = ""  # the verification report
    readings: tuple[CarbonReading, ...] = ()  # a laboratory's, for a carbon content


@dataclass
class Plan:
    """A year's numbers, ready for the engine."""

    through: date | None
    steps: list[Step] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # why they can't be calculated
    processes: dict[str, Process] = field(default_factory=dict)
    entries: dict[str, list[ActivityRecord]] = field(default_factory=dict)  # by process id
    basis: dict[str, Basis] = field(default_factory=dict)  # by input id
    readings: list[CarbonReading] = field(default_factory=list)


def gather(year: int) -> Plan:
    """Everything recorded in the months that are over. The current month's bills are still
    coming, and fuel without its steel would push the figure up."""
    finished = checks.finished_months(year)
    if not finished:
        return Plan(None, problems=[say("No month of %(year)s is over yet.", year=year)])
    plan = Plan(finished[-1])
    entries = (
        ActivityRecord.objects.filter(month__in=finished, quantity__gt=0)
        .select_related("process", "document", "good", "made_in")
        .order_by("month", "id")
    )
    for e in entries:
        plan.entries.setdefault(str(e.process_id), []).append(e)
    plan.readings = list(CarbonReading.in_year(year))
    figures = {f.good_id: f for f in SupplierFigures.objects.filter(year=year)}
    for process in Process.objects.all():
        _add(plan, process, figures, year)
    made = {s.production.id for s in plan.steps}
    for s in plan.steps:
        for other in {o.made_in for o in s.own} - made:
            plan.problems.append(
                say(
                    "%(process)s used something made in %(other)s, which has no steel made recorded.",
                    process=plan.processes[s.production.id],
                    other=Process.objects.get(pk=other),
                )
            )
    if not plan.steps and not plan.problems:
        plan.problems.append(say("No steel made is recorded for %(year)s yet.", year=year))
    return plan


def _add(plan, process, figures, year) -> None:
    entries = plan.entries.get(str(process.pk), [])
    made = [e for e in entries if e.item == "output"]
    burned = [e for e in entries if e.kind == "fuel_invoice"]
    carried = [e for e in entries if ITEMS[e.item].cn]
    if not made:
        if any(e.kind != "electricity_bill" for e in entries):
            plan.problems.append(
                say(
                    "%(process)s used fuel or material in %(year)s but made no steel, so there is nothing to share its emissions over.",
                    process=process,
                    year=year,
                )
            )
        return
    if any(RULESET.counts_indirect(code) for code in process.cn_codes):
        plan.problems.append(
            say(
                "%(process)s makes iron ore pellets or sinter, which also count electricity. Smeltmark can't calculate those yet.",
                process=process,
            )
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
            plan.basis[str(e.pk)] = Basis(WORKED_OUT % {"process": e.made_in})
            continue
        try:
            direct, verified, basis = _per_tonne(e.good, figures.get(e.good_id), year)
        except ValueError:
            problem = say(
                "The EU lists no default value for %(good)s. Check its CN code, %(code)s.",
                good=e.good,
                code=e.good.cn_code_display,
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
    carbonates = []
    for e in entries:
        if e.item in CARBONATES:
            mass = q(e.quantity, e.unit)
            carbonates.append(standard_carbonate(str(e.pk), e.item, mass, FACTORS))
            plan.basis[str(e.pk)] = Basis("Counted as pure rock", (TABLE_3,))
    production = Production(
        str(process.pk),
        process.cn_codes[0],
        output,
        tuple(fuels),
        precursors=tuple(bought),
        carbonates=tuple(carbonates),
        carbon=tuple(_carbon(plan, process, entries)),
    )
    plan.steps.append(Step(production, tuple(own)))
    plan.processes[str(process.pk)] = process


def _carbon(plan, process, entries):
    """The carbon that goes in and the carbon that stays in the product; the rest burns off.

    (EU) 2025/2547, Annex I, asks for this balance where metal is melted (3.15.2) or reduced from
    ore (3.14.2). Rolling and other work on finished steel (3.16.2) has none, but carbon that is
    added there still burns."""
    kiln = process.route == Process.Route.SPONGE_IRON
    for e in entries:
        id, mass = str(e.pk) + CARBON, q(e.quantity, e.unit)
        readings = [
            r
            for r in plan.readings
            if (r.process_id, r.item) == (process.pk, e.item) and r.covers(e.month)
        ]
        if readings and e.item in process.carbon_items:
            plan.basis[id] = Basis(
                "Carbon content from laboratory analyses",
                ("(EU) 2025/2547, Annex II, point B.5.4",),
                readings=tuple(readings),
            )
            yield measured_carbon(id, mass, [r.carbon for r in readings], leaves=e.item == "output")
        elif e.item == "output" and (process.melts or kiln):
            plan.basis[id] = Basis("Standard carbon content", (TABLE_5,))
            yield standard_carbon(id, product_of(process), mass, FACTORS, leaves=True)
        elif e.item in ADDED_CARBON or (process.melts and e.item in FACTORS.carbon):
            plan.basis[id] = Basis("Standard carbon content", (TABLE_5,))
            yield standard_carbon(id, e.item, mass, FACTORS)
        elif e.item in ALLOYS and process.melts:  # the checks make sure its carbon is known
            plan.basis[id] = Basis(
                "Carbon content from the supplier's test certificate",
                ("(EU) 2025/2547, Annex II, point B.5.2",),
            )
            yield Carbon(id, mass, e.carbon / 100)


def product_of(process) -> str:
    """What a process makes, for its carbon. If it makes several kinds, the one that keeps the
    least, so the figure is never too low."""
    kinds = {"7203": "sponge_iron", "7201": "pig_iron"}
    made = {kinds.get(code[:4], "steel") for code in process.cn_codes}
    return min(made, key=lambda kind: FACTORS.carbon[kind])


def _per_tonne(good, figures, year):
    """What a bought material counts at: zero from an exempt country whatever its report says,
    then its maker's verified figures, then the EU default value."""
    if good.country in EXEMPT:
        return (
            q(0, "tCO2/t"),
            True,
            Basis(
                ZERO_FROM % {"country": good.get_country_display()},
                ("(EU) 2025/2547, Annex III, point B",),
            ),
        )
    if figures:
        basis = Basis(
            MAKERS_OWN % {"maker": good.maker, "year": year, "verifier": figures.verifier},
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
        EU_DEFAULT % {"country": origin, "year": year},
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
            [say("Two processes each use what the other made, so neither can be worked out first.")]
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
    """Whether a stored run used exactly these numbers, and would be described the same way. The
    hash doesn't cover names, CN codes of steel made or a supplier's country; a report prints them."""
    return (run.input_hash, run.through, run.factors, run.results) == (
        answer.input_hash,
        plan.through,
        FACTORS.version,
        _results(plan, answer),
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
    groups = defaultdict(list)  # one line each -> (input id, entry)
    for e in entries:
        key = (e.item, e.unit)
        if str(e.pk) in answer.emissions:
            groups[(*key, False, e.good_id, e.made_in_id, False)].append((str(e.pk), e))
        if str(e.pk) + CARBON in answer.emissions:
            measured = bool(plan.basis[str(e.pk) + CARBON].readings)
            groups[(*key, True, None, None, measured)].append((str(e.pk) + CARBON, e))
    order = list(ITEMS)
    lines = [
        _line(plan, answer, groups[key])
        for key in sorted(groups, key=lambda k: (order.index(k[0]), str(k[1:])))
    ]
    brought = sum(Decimal(line["emissions"]) for line in lines if not line["leaves"])
    for line in lines:
        share = Decimal(line["emissions"]) / brought if brought else Decimal(0)
        line["share"] = _digits(max(share, Decimal(0)))
    own = [answer.emissions[i.id].quantity.value for i in _step(plan, pid).production.streams]
    made = [e for e in entries if e.item == "output"]
    power = [e for e in entries if e.item == "electricity"]
    scrap = [e for e in entries if e.item in ("scrap", "iron_scrap")]
    total = result.direct.quantity.value + result.precursor_direct.quantity.value
    other = process.route == Process.Route.OTHER
    return {
        "id": pid,
        "name": process.name,
        "route": process.get_route_display(),
        "cn_codes": process.cn_codes_display,
        "goods": _goods(made),
        "output": _digits(_tonnes(made)),
        "output_entries": [_entry(e) for e in made],
        "electricity": _digits(sum((q(e.quantity, e.unit).to("MWh").value for e in power), ZERO)),
        "electricity_entries": [_entry(e) for e in power],
        "scrap": _digits(_tonnes(scrap)),
        "own_emissions": _digits(result.direct.quantity.value),
        "emissions": _digits(total),
        "per_tonne": _digits(result.see_total.quantity.value),
        "default_share": _digits(answer.default_share[pid]),
        "left_out": say("the carbon in the metal, if this process melts any") if other else "",
        "not_recorded": _not_recorded(process, entries),
        "below_zero": sum(own) < 0,
        "lines": lines,
    }


def _tonnes(entries) -> Decimal:
    return sum((q(e.quantity, e.unit).to("t").value for e in entries), ZERO)


def _goods(made) -> list[dict]:
    """Tonnes of each CN code. An empty code holds what nobody has given a code yet."""
    codes = sorted({e.made_code for e in made})
    return [
        {"cn_code": c, "output": _digits(_tonnes(e for e in made if e.made_code == c))}
        for c in codes
    ]


def _step(plan, pid) -> Step:
    return next(s for s in plan.steps if s.production.id == pid)


def _not_recorded(process, entries) -> list[str]:
    """What such a process often uses and nobody entered. It may simply not have used any."""
    if process.route == Process.Route.ROLLING_MILL:
        return []
    usual = [*CARBONATES, "charge_carbon", "petroleum_coke"]
    if process.melts:
        usual.append("electrodes")
    recorded = {e.item for e in entries}
    return [ITEMS[i].label.split(" (")[0].lower() for i in usual if i not in recorded]


def _line(plan, answer, inputs) -> dict:
    """One fuel or material over the year, or what one maker supplied of it."""
    key, first = inputs[0]
    entries = [e for _, e in inputs]
    carbon, leaves = key.endswith(CARBON), first.item == "output"
    amount = sum(e.quantity for e in entries)
    emissions = sum(answer.emissions[id].quantity.value for id, _ in inputs)
    basis, rate, per = plan.basis[key], emissions / amount, first.unit
    if counted := answer.per_tonne.get(key):
        rate, per = counted.value, "t"
    references = list(basis.references)
    own_rate = _own_rate(plan, key)
    if counted and own_rate is not None and own_rate != counted.value:
        references.append(
            AVERAGED % {"rate": f"{own_rate.normalize():f}", "code": format_cn(first.good.cn_code)}
        )
    label, maker = first.get_item_display(), ""
    if leaves:
        label = "Carbon that stayed in what was made"
    elif carbon and first.item not in ADDED_CARBON:
        label = CARBON_IN % {"item": label[0].lower() + label[1:]}
    elif not carbon:
        maker = str(first.made_in or (first.good.made_by if first.good else ""))
    readings = {r.pk: r for id, _ in inputs for r in plan.basis[id].readings}
    return {
        "kind": ITEMS["output"].kind if maker and first.made_in_id else first.kind,
        "item": first.item,
        "label": label,
        "maker": maker,
        # Only on the line that carries the maker's emissions, not on the one for its carbon.
        "good": None if carbon or not first.good else _good(plan, first.good, key),
        "made_in": "" if carbon or not first.made_in_id else str(first.made_in_id),
        "carbon": carbon,
        "leaves": leaves,
        "amount": _digits(amount),
        "unit": first.unit,
        "rate": _digits(rate),
        "per": per,
        "emissions": _digits(emissions),
        "basis": basis.text,
        "references": references,
        "report": basis.document,
        "entries": [_entry(e) for e in entries],
        # Left out if there are none, so calculations from before there were any still match.
        **({"readings": [_reading(r) for r in readings.values()]} if readings else {}),
    }


def _reading(r) -> dict:
    names = ("sample", "lab", "accreditation", "reason", "method", "period")
    return {
        **{name: getattr(r, name) for name in names},
        "id": str(r.pk),
        "carbon": _digits(r.carbon),
        "document": str(r.document_id),
        "name": str(r.document),
    }


def _good(plan, good, entry_id) -> dict:
    """Who made a bought material: (EU) 2025/2547, Annex IV, points 1.1(22), (23) and (28), and the
    free allocation its maker's report gives."""
    figures = good.figures.filter(year=plan.through.year).first()
    exempt = good.country in EXEMPT
    return {
        "cn_code": good.cn_code,
        "maker": good.maker,
        "plant": good.plant,
        "country": good.get_country_display(),
        "country_code": good.country,
        "registry_id": figures.registry_id if figures else "",
        "free_allocation": ""
        if not figures or figures.free_allocation is None
        else _digits(figures.free_allocation),
        "per_tonne": _digits(_own_rate(plan, entry_id)),  # before averaging with other makers
        "value": "zero" if exempt else "actual" if figures else "default",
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
        "carbon": "" if e.carbon is None else _digits(e.carbon),
        "document": str(e.document_id) if e.document_id else "",
        "name": str(e.document) if e.document_id else "",
        "note": e.note,
        "item": e.get_item_display(),
        "cn_code": e.made_code,
    }
