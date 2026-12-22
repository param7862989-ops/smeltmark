"""What is missing from a year's numbers, or doesn't fit together, before anything is calculated.

(EU) 2025/2547, Annex II, asks for this: no data gaps (point A.2(1)(e)), supporting documents for
every number (A.2(4)), and the plant's own review and validation of its data (A.5, item 22(e)).
It doesn't say how to review. How steel is compared with material here is ours, not the law's."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from cbam_engine import q
from core.words import say

from .forms import months
from .models import (
    ADDED_CARBON,
    CARBONATES,
    COAL_TYPES,
    ITEMS,
    ActivityRecord,
    CarbonReading,
    Process,
    SourceDocument,
    Withdrawal,
)

# Melting and rolling usually turn well over this share of the material into steel. A rule of
# thumb, not from the regulation, so falling below it never stops a calculation.
LOW_SHARE = Decimal("0.7")

ANALYSES_A_YEAR = 4  # recommended: (EU) 2025/2547, Annex II, point B.5.4.2, Table 1

Route = Process.Route


@dataclass(frozen=True)
class Fit:
    """One month's material against its steel, both in tonnes."""

    month: date
    used: Decimal
    made: Decimal

    @property
    def bars(self) -> tuple[int, int]:
        """How long to draw each, in percent of the longer one."""
        longest = max(self.used, self.made)
        return int(self.used * 100 / longest), int(self.made * 100 / longest)


@dataclass
class Finding:
    """One problem and every place it occurs."""

    kind: str  # paint colour: the document kind it is about, or mixed
    title: str
    why: str  # what it means and how to settle it
    must_fix: bool = True  # nothing can be calculated until it is settled
    months: list[date] = field(default_factory=list)
    entries: list[ActivityRecord] = field(default_factory=list)
    documents: list[SourceDocument] = field(default_factory=list)
    fits: list[Fit] = field(default_factory=list)


def finished_months(year: int) -> list[date]:
    """The months of a year that are over, oldest first. Bills for the current one are still to
    come, so nothing is missing from it yet."""
    return [m for m in reversed(months()[1:]) if m.year == year]


def run(year: int) -> list[Finding]:
    """Every problem in one calendar year, which is the reporting period (Article 1 of the
    regulation), the ones that must be fixed first."""
    entries = list(
        ActivityRecord.objects.filter(month__year=year).select_related("process", "document")
    )
    finished = finished_months(year)
    readings = list(CarbonReading.in_year(year))
    found = []
    for process in Process.objects.all():
        mine = [e for e in entries if e.process_id == process.pk]
        found += _process(process, finished, mine)
        measured = [r for r in readings if r.process_id == process.pk]
        found += _carbon(process, finished, [e for e in mine if e.quantity], measured)
    found += _entries([e for e in entries if e.quantity])  # a recorded zero needs no proof
    found += _readings(readings)
    found += _documents()
    return sorted(found, key=lambda f: not f.must_fix)


def _tonnes(entries) -> Decimal:
    return sum((q(e.quantity, e.unit).to("t").value for e in entries), Decimal(0))


def _process(process, finished, entries) -> list[Finding]:
    by_month = {m: defaultdict(list) for m in finished}  # month -> document kind -> entries
    for e in entries:
        if e.month in by_month:
            by_month[e.month][e.kind].append(e)
    recorded = [m for m in finished if by_month[m]]
    logged = [m for m in recorded if by_month[m]["production_log"]]
    made = {m: _tonnes(by_month[m]["production_log"]) for m in logged}
    metal = {
        m: [e for e in by_month[m]["material_invoice"] if e.item not in ADDED_CARBON + CARBONATES]
        for m in logged
    }
    used = {m: _tonnes(metal[m]) for m in logged}
    running = [m for m in logged if made[m]]

    found = [
        Finding(
            "production_log",
            say("Nothing recorded for %(process)s", process=process),
            say(
                "The report covers every month of the year. If it didn't run, enter 0 for steel "
                "made by hand and say so."
            ),
            months=[m for m in finished if m not in recorded],
        ),
        Finding(
            "production_log",
            say("No steel made recorded for %(process)s", process=process),
            say("Emissions are worked out per tonne made. Add the production log."),
            months=[m for m in recorded if m not in logged],
        ),
        Finding(
            "electricity_bill",
            say("No electricity recorded for %(process)s", process=process),
            say(
                "Add the bill. If one bill covers several processes, enter each one's share. "
                "Electricity doesn't change the emissions counted for steel."
            ),
            must_fix=False,
            months=[m for m in running if not by_month[m]["electricity_bill"]],
        ),
        *_fuel(process, running, by_month),
        *_material(process, logged, made, used),
        *_added(process, running, {e.item for e in entries}),
    ]
    return [f for f in found if f.months or f.fits]


def _fuel(process, running, by_month) -> list[Finding]:
    """A fuel used in some months but not others may be a missing invoice."""
    burned = {}  # fuel -> months it is recorded in; all coal counts as one fuel
    for m in by_month:
        for e in by_month[m]["fuel_invoice"]:
            burned.setdefault("coal" if e.item in COAL_TYPES else e.item, set()).add(m)
    if not burned and process.route in (Route.SPONGE_IRON, Route.ROLLING_MILL):
        kiln = process.route == Route.SPONGE_IRON
        why = (
            say("A sponge iron kiln can't run without coal or gas. Add the fuel invoices.")
            if kiln
            else say(
                "Most mills burn fuel to reheat the steel. If yours does, add the fuel invoices."
            )
        )
        title = say("No fuel recorded for %(process)s", process=process)
        return [Finding("fuel_invoice", title, why, must_fix=kiln, months=running)]
    return [
        Finding(
            "fuel_invoice",
            say(
                "No %(item)s recorded for %(process)s",
                item=say("coal") if fuel == "coal" else _name(fuel),
                process=process,
            ),
            say(
                "It is recorded in other months, so an invoice may be missing. If none was used, "
                "enter 0 by hand and say so."
            ),
            must_fix=False,
            months=[m for m in running if m not in burned[fuel]],
        )
        for fuel in burned
    ]


def _carbon(process, finished, entries, readings) -> list[Finding]:
    """Laboratory readings of carbon: do they cover the year, and both sides of the balance?"""
    readings = [r for r in readings if r.item in process.carbon_items]
    if not readings:
        return []
    covered, open_months = set(), defaultdict(set)  # (item, month); item -> months
    for e in entries:
        if e.month in finished and e.item in process.carbon_items:
            if any(r.item == e.item and r.covers(e.month) for r in readings):
                covered.add((e.item, e.month))
            else:
                open_months[e.item].add(e.month)
    one_sided = {m for item, m in covered if item != "output" and m in open_months["output"]}
    measured = sorted({r.item for r in readings})
    wanted = -(-ANALYSES_A_YEAR * len(finished) // 12)  # rounded up
    found = [
        Finding(
            "lab_report",
            say(
                "Carbon measured in what goes into %(process)s, but not in what it makes",
                process=process,
            ),
            say(
                "Counting a measured value on one side and the EU's standard value on the other can "
                "make the figure too low. Add a laboratory report on what was made in these months "
                "too, or remove the readings of the material."
            ),
            months=sorted(one_sided),
        )
    ]
    for item in measured:
        name, count = _name(item), sum(r.item == item for r in readings)
        found.append(
            Finding(
                "lab_report",
                say(
                    "Some months with no laboratory reading of %(item)s in %(process)s",
                    item=name,
                    process=process,
                ),
                say(
                    "These months use the EU's standard value, because a reading holds only for the "
                    "months its sample stands for. If there are more analyses, add them."
                ),
                must_fix=False,
                months=sorted(open_months[item] - one_sided),
            )
        )
        if count < wanted:
            places = {r.document_id: r.document for r in readings if r.item == item}
            found.append(
                Finding(
                    "lab_report",
                    say(
                        "Few laboratory readings of %(item)s in %(process)s",
                        item=name,
                        process=process,
                    ),
                    say(
                        "The EU recommends at least %(wanted)s analyses a year, spread over it. So far "
                        "there is %(count)s, and your verifier may ask why."
                        if count == 1
                        else "The EU recommends at least %(wanted)s analyses a year, spread over it. "
                        "So far there are %(count)s, and your verifier may ask why.",
                        wanted=ANALYSES_A_YEAR,
                        count=count,
                    ),
                    must_fix=False,
                    documents=list(places.values()),
                )
            )
    return [f for f in found if f.months or f.documents]


def _added(process, running, recorded) -> list[Finding]:
    """Things a process can hardly do without, so leaving them out for a whole year is a gap."""
    if process.route == Route.ELECTRIC_ARC_FURNACE and "electrodes" not in recorded:
        return [
            Finding(
                "material_invoice",
                say("No electrodes recorded for %(process)s", process=process),
                say(
                    "An arc furnace burns its electrodes away, and that counts. Enter the weight "
                    "used, which is what you bought less what is still in stock."
                ),
                months=running,
            )
        ]
    if process.route == Route.SPONGE_IRON and not recorded & set(CARBONATES):
        return [
            Finding(
                "material_invoice",
                say("No limestone or dolomite recorded for %(process)s", process=process),
                say(
                    "Most kilns add one of them to take out sulphur, and it gives off CO2. If yours "
                    "does, add the invoices."
                ),
                must_fix=False,
                months=running,
            )
        ]
    return []


def _name(item: str) -> str:
    label = say(ITEMS[item].label)
    return label if label.isupper() else label.lower()


def _material(process, logged, made, used) -> list[Finding]:
    """The steel made has to come from the material used."""
    if process.route == Route.SPONGE_IRON:
        return []  # it is made from iron ore, which isn't recorded
    # Other processes may add weight that isn't recorded, such as zinc.
    certain = process.route != Route.OTHER
    fits = [Fit(m, used[m], made[m]) for m in logged if used[m]]
    return [
        Finding(
            "material_invoice",
            say("No material recorded for %(process)s", process=process),
            say(
                "Steel was made, so something was melted or rolled. Add the scrap, sponge iron, "
                "billets or other material it was made from."
            ),
            must_fix=certain,
            months=[m for m in logged if made[m] and not used[m]],
        ),
        Finding(
            "material_invoice",
            say("More steel than material in %(process)s", process=process),
            say(
                "Steel can't weigh more than what it was made from. Look for a missing material "
                "invoice, a wrong unit, or material entered in the month it was bought instead of "
                "the month it was used."
            ),
            must_fix=certain,
            fits=[f for f in fits if f.made > f.used],
        ),
        Finding(
            "production_log",
            say("Little steel for the material used in %(process)s", process=process),
            say(
                "Less than %(share)s of the material became steel, which is unusually low. Look for steel that wasn't recorded, or material entered when it was bought instead of when it was used.",
                share=f"{LOW_SHARE:.0%}",
            ),
            must_fix=False,
            fits=[f for f in fits if f.made < f.used * LOW_SHARE],
        ),
    ]


def _entries(entries) -> list[Finding]:
    replaced = set(
        SourceDocument.objects.filter(replaced_by__isnull=False).values_list("pk", flat=True)
    )
    withdrawn = set(Withdrawal.objects.values_list("document_id", flat=True))
    found = [
        Finding(
            "material_invoice",
            say("Material with no maker"),
            say(
                "These bring their maker's emissions into your steel. Open each one and say who "
                "made it."
            ),
            entries=[e for e in entries if e.needs_maker],
        ),
        Finding(
            "material_invoice",
            say("Alloys with no carbon content"),
            say(
                "The carbon in them burns off in the furnace. Open each one and enter the percentage "
                "from the supplier's test certificate."
            ),
            entries=[e for e in entries if e.needs_carbon],
        ),
        Finding(
            "fuel_invoice",
            say("Coal with no type"),
            say(
                "Coking coal, non-coking coal and lignite each have their own emission factor. Open "
                "each one and choose the type. Ask the supplier if the invoice doesn't say."
            ),
            entries=[e for e in entries if e.item == "coal"],
        ),
        Finding(
            "production_log",
            say("Steel made with no CN code"),
            say(
                "This process makes several CN codes, and the report gives the tonnes of each. Open "
                "each number and choose the code. If one number covers several codes, split it. The "
                "emissions per tonne don't depend on it."
            ),
            must_fix=False,
            entries=[e for e in entries if e.item == "output" and not e.made_code],
        ),
        Finding(
            "mixed",
            say("Numbers from a file that was replaced"),
            say("Check each one against the new version and confirm it again."),
            entries=[e for e in entries if e.document_id in replaced],
        ),
        Finding(
            "mixed",
            say("Numbers from a file that was withdrawn"),
            say(
                "Someone added them while the file was being withdrawn. Remove each one, or add the "
                "right file and take the number from it."
            ),
            entries=[e for e in entries if e.document_id in withdrawn],
        ),
        Finding(
            "mixed",
            say("Numbers with no document"),
            say(
                "The verifier will ask for proof of each one. If there is a bill or log, add it, take "
                "the number from it, then remove the one entered by hand."
            ),
            must_fix=False,
            entries=[e for e in entries if not e.document_id],
        ),
    ]
    return [f for f in found if f.entries]


def _readings(readings) -> list[Finding]:
    old = {r.document.versions()[0] for r in readings if hasattr(r.document, "replaced_by")}
    if not old:
        return []
    return [
        Finding(
            "lab_report",
            say("Laboratory readings from a file that was replaced"),
            say("Check each one against the new version and confirm it again."),
            documents=sorted(old, key=str),
        )
    ]


def _documents() -> list[Finding]:
    """Documents nobody has taken a number from. They have no month, so they show in every year."""
    unused = [
        d
        for d in SourceDocument.objects.filter(
            replaced_by=None, entries=None, withdrawal=None
        ).exclude(kind__in=(SourceDocument.Kind.VERIFICATION_REPORT, SourceDocument.Kind.EVIDENCE))
        if not any(
            model.objects.filter(document__in=d.versions()).exists()
            for model in (ActivityRecord, CarbonReading)
        )
    ]
    if not unused:
        return []
    return [
        Finding(
            "mixed",
            say("Documents with nothing taken from them"),
            say("Open each one and confirm the numbers on it, so nothing on them is left out."),
            must_fix=False,
            documents=unused,
        )
    ]
