"""Specific embedded free allocation (SEFA) of a good, by (EU) 2025/2620, point 3 of its Annex.

EU steelmakers still get some emission allowances free. An importer's bill is reduced to match, by
this many tonnes of CO2e for each tonne of the good:

    SFA_proc = CBAM factor x correction factor x BM*      equation 2; BM* is column A
    SEFA_g   = SFA_proc + sum_i (M_i / AL) x SEFA_i       equations 4 and 5
    SEFA_i   = CBAM factor x correction factor x BM       equation 6; BM is column B

A bought precursor counts at its maker's verified figure, or else at column B for the production
route the EU assumes for its country. Makers of one CN code are averaged by weight (Article 4).

`data/eu-2025-2620.csv` is the steel part of the table in point 5.3. Its routes: C to E are carbon
steel and F to H low-alloy steel, from a blast furnace, from sponge iron, and from scrap; J is
high-alloy steel. `from` is the first year a value holds.
"""

import csv
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from pathlib import Path

from .defaults import EXEMPT, default_route
from .rulesets import RuleSet

HIGH_ALLOY = Decimal(8)  # % of alloying elements: point 5.2.3


@dataclass(frozen=True)
class AllocationRules:
    version: str
    benchmarks: str  # the file in data/
    cbam_factors: dict[int, Decimal]
    correction: Decimal  # the cross-sectoral correction factor, the same in each of those years

    def factor(self, year: int) -> Decimal:
        if year not in self.cbam_factors:
            raise ValueError(f"no free allocation rules for {year} in {self.version}")
        return self.cbam_factors[year] * self.correction


# CBAM factors: Article 10a(1a) of Directive 2003/87/EC. Correction factor: Implementing Decision
# (EU) 2026/1862, 100% for 2026 to 2030. The benchmarks hold for the same years.
EU_2025_2620_V1 = AllocationRules(
    version="eu-2025-2620-v1",
    benchmarks="eu-2025-2620",
    cbam_factors={
        2026: Decimal("0.975"),
        2027: Decimal("0.95"),
        2028: Decimal("0.9"),
        2029: Decimal("0.775"),
        2030: Decimal("0.515"),
    },
    correction=Decimal(1),
)


@dataclass(frozen=True)
class Bought:
    """A precursor from another plant."""

    cn_code: str
    country: str  # ISO code
    tonnes: Decimal
    verified: Decimal | None = None  # SEFA from its maker's verification report


@dataclass(frozen=True)
class Good:
    cn_code: str
    tonnes: Decimal
    alloys: Decimal = Decimal(0)  # % of manganese, chromium, nickel and the rest together


@dataclass(frozen=True)
class Process:
    """One production process. It has no blast furnace: the app doesn't offer one."""

    id: str
    goods: tuple[Good, ...]
    bought: tuple[Bought, ...] = ()
    own: tuple[tuple[str, Decimal], ...] = ()  # (the process that made it, tonnes)

    @property
    def tonnes(self) -> Decimal:
        return sum((g.tonnes for g in self.goods), Decimal(0))


@dataclass(frozen=True)
class Benchmark:
    value: Decimal  # t CO2e/t
    route: str  # the letter in the table, or nothing if the code has only one value


@dataclass(frozen=True)
class Allocation:
    benchmark: Benchmark
    process: Decimal  # t CO2e/t from the good's own process
    precursors: Decimal  # t CO2e/t that came with what it was made from
    total: Decimal  # the SEFA


@cache
def _table(name: str) -> dict[tuple[str, str], dict[str, dict[int, Decimal]]]:
    found = defaultdict(lambda: defaultdict(dict))
    with (Path(__file__).parent / "data" / f"{name}.csv").open(newline="") as f:
        for row in csv.DictReader(f):
            cell = found[row["cn"], row["column"]]
            cell[row["route"]][int(row["from"])] = Decimal(row["value"])
    return {key: dict(cell) for key, cell in found.items()}


def _cell(cn_code: str, column: str, year: int, rules: AllocationRules) -> dict[str, Decimal]:
    """Route -> benchmark, as they stand in that year."""
    cell = _table(rules.benchmarks).get((cn_code.replace(" ", ""), column))
    if cell is None:
        raise ValueError(f"no CBAM benchmark for CN {cn_code}")
    return {r: v[max(start for start in v if start <= year)] for r, v in cell.items()}


def has_benchmark(cn_code: str, rules: AllocationRules = EU_2025_2620_V1) -> bool:
    """The table lists every 8-digit code of the steel goods, so a code not in it is wrong."""
    return (cn_code.replace(" ", ""), "A") in _table(rules.benchmarks)


def process_benchmark(good: Good, year: int, rules: AllocationRules) -> Benchmark:
    """Column A. Without a blast furnace, scrap and sponge iron have the same value in it (a test
    checks this), so only the alloys matter."""
    cell = _cell(good.cn_code, "A", year, rules)
    if "J" in cell:
        route = "J" if good.alloys >= HIGH_ALLOY else "H"
    else:
        route = "E" if "E" in cell else ""
    return Benchmark(cell[route], route)


def default_benchmark(
    cn_code: str, country: str, year: int, ruleset: RuleSet, rules: AllocationRules
) -> Benchmark:
    """Column B, for the production route behind the EU's default emissions (point 5.1)."""
    cell = _cell(cn_code, "B", year, rules)
    if len(cell) == 1:
        ((route, value),) = cell.items()
        return Benchmark(value, route)
    route = next((r for r in default_route(cn_code, country, ruleset).split("/") if r in cell), "")
    if not route:
        raise ValueError(f"no production route for CN {cn_code} from {country}")
    return Benchmark(cell[route], route)


def bought_allocation(b: Bought, year: int, ruleset: RuleSet, rules: AllocationRules) -> Decimal:
    if b.country in EXEMPT:
        return Decimal(0)  # its emissions count as zero, so there is nothing to take off either
    if b.verified is not None:
        return b.verified
    return rules.factor(year) * default_benchmark(b.cn_code, b.country, year, ruleset, rules).value


def allocate(
    processes, year: int, ruleset: RuleSet, rules: AllocationRules = EU_2025_2620_V1
) -> tuple[dict[tuple[str, str], Allocation], dict[str, Decimal]]:
    """The SEFA of each good, by process id and CN code, and of each bought CN code. A process must
    come after the ones whose steel it uses."""
    by_code = defaultdict(list)
    for p in processes:
        for b in p.bought:
            by_code[b.cn_code].append(b)
    bought = {}
    for code, items in by_code.items():
        each = [(b.tonnes, bought_allocation(b, year, ruleset, rules)) for b in items]
        values = {v for _, v in each}
        bought[code] = (  # with one value there is nothing to average, and no rounding
            values.pop()
            if len(values) == 1
            else sum(t * v for t, v in each) / sum(t for t, _ in each)
        )
    goods, made = {}, {}  # made: the average of what a process made, for the next process
    for p in processes:
        carried = sum((b.tonnes * bought[b.cn_code] for b in p.bought), Decimal(0))
        carried += sum((tonnes * made[source] for source, tonnes in p.own), Decimal(0))
        for g in p.goods:
            benchmark = process_benchmark(g, year, rules)
            own = rules.factor(year) * benchmark.value
            came = carried / p.tonnes
            goods[p.id, g.cn_code] = Allocation(benchmark, own, came, own + came)
        totals = {g.cn_code: goods[p.id, g.cn_code].total for g in p.goods}
        same = len(set(totals.values())) == 1
        made[p.id] = (
            next(iter(totals.values()))
            if same
            else sum(g.tonnes * totals[g.cn_code] for g in p.goods) / p.tonnes
        )
    return goods, bought
