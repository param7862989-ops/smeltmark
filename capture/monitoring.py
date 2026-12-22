"""The monitoring plan: what it still needs, its contents, and making the PDF.

Its contents are the template in (EU) 2025/2547, Annex II, point A.5. The section numbers printed in
it are that template's. Everything it prints is copied into `MonitoringPlan.details`, so a plan
stays as it was whatever is edited later."""

import uuid
from collections import defaultdict
from dataclasses import dataclass

from django.utils.timezone import localtime

from cbam_engine import FACTOR_SETS, allocation
from cbam_engine.defaults import EXEMPT
from cbam_engine.factors import TABLE_3, TABLE_5
from cbam_engine.goods import category
from core.words import both, join, say

from . import reports
from .emissions import FACTORS, RULESET, product_of
from .models import (
    ADDED_CARBON,
    ALLOYS,
    CARBONATES,
    ITEMS,
    MEASURED,
    ActivityRecord,
    CarbonReading,
    Installation,
    MonitoringPlan,
    PlanDetails,
    Process,
    StreamMethod,
    YearDetails,
    format_cn,
)

ALLOCATION = allocation.EU_2025_2620_V1


class NotReady(Exception):
    """The plan can't be made yet; `missing(year)` says why."""


class NeedsReason(Exception):
    """It differs from the last one, and nobody has said what changed and why."""


# --- source streams ---------------------------------------------------------


@dataclass
class Stream:
    """One fuel, material or product of one process, and how its quantity is found."""

    process: Process
    item: str
    recorded: bool  # it has numbers this year; if not, someone said it will be used
    shared: bool  # one document is split between this process and another
    method: StreamMethod | None
    labs: list[CarbonReading]

    @property
    def label(self) -> str:
        return ITEMS[self.item].label

    @property
    def kind(self) -> str:
        return ITEMS[self.item].kind

    @property
    def analysed(self) -> bool:
        return self.item in self.process.carbon_items and bool(
            self.labs or (self.method and self.method.sampling)
        )

    @property
    def lacks(self) -> list[str]:
        if self.method is None:
            return [say("how it is measured")]
        found = []
        if self.shared and not self.method.split:
            found.append(say("how a bill shared with another process is divided"))
        if self.labs and not self.method.sampling:
            found.append(say("the sampling plan for its laboratory analyses"))
        return found


def streams(year: int) -> list[tuple[Process, list[Stream]]]:
    """Every process with what it used and made this year, and what it is planned to use. Each has
    a product, recorded or not, because its tonnes divide the emissions."""
    entries = ActivityRecord.objects.filter(month__year=year, quantity__gt=0, item__in=MEASURED)
    recorded, users = defaultdict(set), defaultdict(set)
    for process, item, document in entries.values_list("process", "item", "document"):
        recorded[process].add(item)
        if document and item != "output":  # one log can list what several processes made
            users[item, document].add(process)
    shared = {(p, item) for (item, _), who in users.items() if len(who) > 1 for p in who}
    methods = defaultdict(dict)
    for m in StreamMethod.objects.select_related("meter"):
        methods[m.process_id][m.item] = m
    labs = defaultdict(list)
    for r in CarbonReading.in_year(year):
        if r.item in r.process.carbon_items:
            labs[r.process_id, r.item].append(r)
    found = []
    for p in Process.objects.all():
        items = {"output", *recorded[p.pk], *methods[p.pk]}
        rows = [
            Stream(
                p,
                item,
                item in recorded[p.pk],
                (p.pk, item) in shared,
                methods[p.pk].get(item),
                labs[p.pk, item],
            )
            for item in sorted(items, key=MEASURED.index)
        ]
        found.append((p, rows))
    return found


# --- what is missing --------------------------------------------------------


def missing(year: int) -> dict[str, list[str]]:
    """What stands in the way of a plan, by where it is settled."""
    if not Installation.objects.exists() or not Process.objects.exists():
        return {"plant": [say("Set up the plant and its processes first.")]}
    flows = streams(year)
    questions, cannot = reports.unanswered(
        YearDetails.objects.filter(year=year).first() or YearDetails(year=year)
    )
    details = PlanDetails.objects.first() or PlanDetails()
    found = {
        "cannot": cannot + _structure(flows),
        "checks": _unclear(year),
        "processes": [why for p, _ in flows for why in _process_lacks(p)],
        "measuring": [
            say("%(item)s, %(process)s: %(lacks)s.", item=s.label, process=p, lacks=both(s.lacks))
            for p, rows in flows
            for s in rows
            if s.lacks
        ],
        "details": [
            say(PlanDetails._meta.get_field(name).verbose_name)
            for name in PlanDetails.TEXTS
            if not getattr(details, name)
        ],
        "year": questions,
    }
    return {where: what for where, what in found.items() if what}


def _process_lacks(p) -> list[str]:
    wanted = {
        say("what happens in it"): p.description,
        say("where CO2 comes out"): p.emission_sources,
        say("whether it uses up iron or steel it makes itself"): p.joint is not None,
    }
    lacking = [what for what, there in wanted.items() if not there]
    return [say("%(process)s: %(lacks)s.", process=p, lacks=join(lacking))] if lacking else []


def _structure(flows) -> list[str]:
    """What can't be described, because it can't be calculated or the regulation doesn't allow it."""
    found, makers = [], defaultdict(list)
    for p, _ in flows:
        if p.route == Process.Route.OTHER:
            found.append(
                say(
                    "%(process)s has the route Other, so Smeltmark doesn't know whether it melts metal and can't say how its carbon is counted.",
                    process=p,
                )
            )
        for code in p.cn_codes:
            makers[code].append(str(p))
            if RULESET.counts_indirect(code):
                found.append(
                    say(
                        "CN %(code)s also counts electricity. Smeltmark can't yet.",
                        code=format_cn(code),
                    )
                )
            elif not category(code):
                found.append(
                    say(
                        "CBAM doesn't cover CN %(code)s, which %(process)s makes.",
                        code=format_cn(code),
                        process=p,
                    )
                )
            elif not allocation.has_benchmark(code):
                found.append(
                    say(
                        "CN %(code)s isn't in the EU's list of steel codes. Check all 8 digits.",
                        code=format_cn(code),
                    )
                )
    for code, names in makers.items():
        if len(names) > 1:
            found.append(
                say(
                    "CN %(code)s is made in %(names)s. The EU wants one process for each CN code: Regulation (EU) 2025/2547, Article 4(1) and (6). Set them up as one, or correct the codes.",
                    code=format_cn(code),
                    names=both(names),
                )
            )
    return found


def _unclear(year) -> list[str]:
    """Entries the plan can't place."""
    entries = ActivityRecord.objects.filter(month__year=year, quantity__gt=0)
    found = []
    if entries.filter(item="coal").exists():
        found.append(say("Some coal doesn't say which type it is."))
    unmade = [e for e in entries.select_related("process") if e.needs_maker]
    for label in sorted({e.get_item_display() for e in unmade}):
        found.append(say("Some %(item)s doesn't say who made it.", item=say(label).lower()))
    for good in _goods(entries):
        if good.country not in EXEMPT and not _default_benchmark(good, year):
            found.append(
                say(
                    "The EU has no benchmark for %(good)s, CN %(code)s. Check its code.",
                    good=good,
                    code=good.cn_code_display,
                )
            )
    return found


def _goods(entries) -> list:
    """The makers of what was bought, each once."""
    used = entries.filter(good__isnull=False).select_related("good")
    return sorted({e.good for e in used}, key=lambda g: (g.item, g.maker, g.plant))


# --- what the plan says -----------------------------------------------------


def contents(org, year: int) -> dict:
    """Everything in the plan, in text, as it stands now. Only call it if nothing is missing."""
    details = YearDetails.objects.get(year=year)
    flows = streams(year)
    entries = ActivityRecord.objects.filter(month__year=year, quantity__gt=0)
    own = defaultdict(set)  # process id -> (item, name of the process that made it)
    for process, item, maker in entries.filter(made_in__isnull=False).values_list(
        "process", "item", "made_in__name"
    ):
        own[process].add((item, maker))
    meters = {s.method.meter for _, rows in flows for s in rows if s.method.meter}
    return {
        "operator": org.name,
        "plant": Installation.objects.get().identity(),
        "controls": PlanDetails.objects.get().facts(),
        "own_power": details.own_power,
        "ruleset": RULESET.version,
        "factors": FACTORS.version,
        "allocation": ALLOCATION.version,
        "meters": [m.facts() for m in sorted(meters, key=lambda m: m.name)],
        "processes": [_process(p, rows, own[p.pk], entries, year) for p, rows in flows],
    }


def _process(p, rows, own, entries, year) -> dict:
    return {
        "name": p.name,
        "route": p.get_route_display(),
        "electric": p.melts,
        "balance": p.melts or p.route == Process.Route.SPONGE_IRON,
        "description": p.description,
        "sources": [line.strip() for line in p.emission_sources.splitlines() if line.strip()],
        "joint": [{"cn_code": c, "category": category(c).name} for c in p.joint_codes],
        "goods": [
            {
                "cn_code": c,
                "category": category(c).name,
                "benchmarks": _benchmarks(c, year),
            }
            for c in p.cn_codes
        ],
        "streams": [_stream(s) for s in rows],
        "own": [
            {"item": ITEMS[item].label, "made_in": maker}
            for item, maker in sorted(own, key=lambda o: (MEASURED.index(o[0]), o[1]))
        ],
        "bought": [
            {
                "item": g.get_item_display(),
                "cn_code": g.cn_code,
                "maker": g.maker,
                "plant": g.plant,
                "country": g.get_country_display(),
                "benchmark": _default_benchmark(g, year),
            }
            for g in _goods(entries.filter(process=p))
        ],
    }


def _benchmarks(code, year) -> list[dict]:
    """Column A. Some codes have a second value for high-alloy steel, which depends on what is made."""
    values = [
        allocation.process_benchmark(allocation.Good(code, 1, alloys), year, ALLOCATION)
        for alloys in (0, allocation.HIGH_ALLOY)
    ]
    if values[0] == values[1]:
        values = values[:1]
    return [{"value": str(b.value), "route": b.route} for b in values]


def _default_benchmark(good, year) -> str:
    """Column B, for a maker without a verified figure. Empty if there is none."""
    if good.country in EXEMPT:
        return ""
    try:
        found = allocation.default_benchmark(good.cn_code, good.country, year, RULESET, ALLOCATION)
    except ValueError:
        return ""
    return str(found.value)


def _stream(s) -> dict:
    m = s.method
    return {
        "item": s.item,
        "label": s.label,
        "kind": s.kind,
        "precursor": bool(ITEMS[s.item].cn),
        "source": SOURCES[m.source],
        "meter": m.meter.name if m.meter else "",
        "location": m.meter.location if m.meter else "",
        "stock": m.stock,
        "why": WHY.get(m.why, ""),
        "justification": m.justification,
        "split": m.split,
        "cross_check": m.cross_check,
        "sampling": m.sampling if s.analysed else "",
        "labs": _labs(s.labs),
        "method": method_of(s.process, s.item),
        "factors": factors_of(s.process, s.item),
    }


SOURCES = {  # points B.4.1 and B.4.2
    "point": "Metered by the operator where it is used or made (B.4.1(a)).",
    "batch": "Weighed by the operator, each delivery or batch, corrected for stock (B.4.1(b)).",
    "invoice": "Invoices of an independent trade partner, corrected for stock (B.4.1(b) and B.4.2).",
    "theirs": "Direct readings of a meter outside the operator's control (B.4.1(a) and B.4.2).",
}
WHY = {  # point B.4.2
    "none_here": "The operator has no measurement system of its own for it.",
    "cost": "The operator's own measurement isn't technically feasible or would incur unreasonable "
    "costs.",
    "better": "The operator has evidence that the other measurement is more reliable.",
}


def _labs(readings) -> list[dict]:
    """Each laboratory and test method once, so another sample doesn't change the plan."""
    names = ("lab", "accreditation", "reason", "method")
    found = {tuple(getattr(r, name) for name in names) for r in readings}
    return [dict(zip(names, row, strict=True)) for row in sorted(found)]


def method_of(p, item) -> str:
    """How its CO2 is worked out: "standard" (equation 5), "process" (equation 11), "balance"
    (equation 12), or nothing if it gives off none here. It follows what `emissions.py` does, and a
    test compares the two."""
    if ITEMS[item].kind == "fuel_invoice":
        return "standard"
    if item in CARBONATES:
        return "process"
    kiln = p.route == Process.Route.SPONGE_IRON
    if item == "output":
        return "balance" if p.melts or kiln else ""
    if item in ADDED_CARBON or (p.melts and (item in FACTORS.carbon or item in ALLOYS)):
        return "balance"
    return ""


def factors_of(p, item) -> list[dict]:
    """The calculation factors of a stream: point B.3.4, with the standard values point B.5.2 wants
    laid down. A factor without a value is found for each delivery."""

    def row(name, value, unit, *sources):
        text = value if isinstance(value, str) else f"{value.normalize():f}"
        return {"name": name, "value": text, "unit": unit, "sources": list(sources)}

    factors = FACTOR_SETS[FACTORS.version]
    method = method_of(p, item)
    if method == "standard":
        fuel = factors.fuels[item]
        heat, *weight = fuel.sources
        rows = [row("Net calorific value", n.value, n.unit, *fuel.sources) for n in fuel.ncv]
        if fuel.kl_per_tonne:
            rows[0]["sources"] = [heat]
            rows.append(row("Volume of a tonne", fuel.kl_per_tonne, "kL/t", *weight))
        return [
            *rows,
            row("Emission factor", fuel.emission_factor.value, "t CO2/TJ", heat),
            row("Oxidation factor", "1", "", "Annex II, point B.3.1.1"),
        ]
    if method == "process":
        return [
            row("Emission factor", factors.carbonates[item].value, "t CO2/t", TABLE_3),
            row("Conversion factor", "1", "", "Annex II, point B.3.1.2"),
        ]
    if method == "balance":
        if item in ALLOYS:
            certificate = "The supplier's test certificate for each delivery"
            return [row("Carbon content", "", "%", certificate)]
        name = product_of(p) if item == "output" else item
        return [row("Carbon content", factors.carbon[name] * 100, "%", TABLE_5)]
    return []


# --- making it --------------------------------------------------------------


def latest() -> MonitoringPlan | None:
    """The last plan made, whichever year it is for."""
    return MonitoringPlan.objects.order_by("-made_at").first()


def is_current(plan, org) -> bool:
    """Whether a new version would say the same. Only call it if nothing is missing."""
    return plan.details == contents(org, plan.year)


def make(org, user, year: int, changes: str = "") -> tuple[MonitoringPlan, bool]:
    """Make the plan and store it. If nothing has changed, the last version is the answer; the
    second value says whether a new one was made."""
    if missing(year):
        raise NotReady
    last = MonitoringPlan.objects.filter(year=year).first()
    if last and is_current(last, org):
        return last, False
    # A change needs a reason, on record: points A.2(2) and (3).
    earlier = list(MonitoringPlan.objects.order_by("made_at"))
    if earlier and not changes:
        raise NeedsReason
    plan = MonitoringPlan(
        id=uuid.uuid4(),
        organisation=org,
        year=year,
        version=last.version + 1 if last else 1,
        changes=changes if earlier else "",
        details=contents(org, year),
        made_by=user,
    )
    data = reports.pdf(html(plan, earlier))
    plan.sha256 = reports.fingerprint(data)
    noted = {"plan": str(plan.id), "sha256": plan.sha256, "changes": plan.changes}
    if not reports.store(plan, {"file": data}, "plan.make", **noted):
        return MonitoringPlan.objects.filter(year=year).first(), False
    return plan, True


def html(plan, earlier=()) -> str:
    return reports.in_english(
        "capture/monitoring_plan.html",
        {
            **plan.details,
            "details": plan.details,
            "report": plan,  # the name the shared style uses
            "made_on": localtime(),
            "earlier": earlier,
            "flows": [_flow(p) for p in plan.details["processes"]],
            "standard": _standard_values(plan.details),
            "analysed": any(s["sampling"] for p in plan.details["processes"] for s in p["streams"]),
        },
    )


def _flow(p) -> dict:
    """One process in the diagram of point 13: what crosses the plant's boundary, and what comes
    from another process inside it."""
    own = {o["item"] for o in p["own"]}
    bought = {b["item"] for b in p["bought"]}
    used = [s for s in p["streams"] if s["item"] != "output"]
    return {
        "name": p["name"],
        "route": p["route"],
        "bought": [s for s in used if s["label"] in bought or s["label"] not in own],
        "own": p["own"],
        "goods": p["goods"],
        "gives_off": any(s["method"] for s in used),
    }


def _standard_values(details) -> list[dict]:
    """Each standard value once, however many processes use it."""
    found = {}
    for p in details["processes"]:
        for s in p["streams"]:
            label = "Product made" if s["item"] == "output" else s["label"]
            for f in s["factors"]:
                row = {"label": label, "kind": s["kind"], **f}
                found.setdefault((label, f["name"], f["value"], f["unit"]), row)
    return list(found.values())
