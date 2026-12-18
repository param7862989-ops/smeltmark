"""A whole plant: several processes, where one may use what another made.

(EU) 2025/2547, Annex III, point B: a good's own precursors are worked out first, by the same
method, and then counted in the good. Article 14(2): bought precursors of one CN code from several
makers count at their weighted average over the plant. Using each maker's own figure for a process
needs proof of which material went where (Article 14(3)), which isn't supported.
"""

import json
from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from graphlib import CycleError, TopologicalSorter

from .calc import (
    TCO2,
    TCO2_PER_T,
    Line,
    Precursor,
    Production,
    Result,
    T,
    calculate,
    direct_emissions,
    hash_of,
)
from .rulesets import RuleSet
from .units import Quantity

NONE = frozenset()


class Circular(ValueError):
    """Processes that use each other's goods, so neither can be worked out first."""


@dataclass(frozen=True)
class OwnPrecursor:
    """Something one process used that another process of the same plant made."""

    id: str
    mass: Quantity
    made_in: str  # the other production's id


@dataclass(frozen=True)
class Step:
    """One process. Its production holds only bought precursors."""

    production: Production
    own: tuple[OwnPrecursor, ...] = ()


@dataclass(frozen=True)
class PlantResult:
    ruleset_version: str
    inputs: dict  # everything the numbers came from, ready for JSON
    input_hash: str  # of `inputs`
    results: dict[str, Result]  # by production id
    # Direct tCO2 each input brought, by its id. Negative for carbon that left in the product.
    emissions: dict[str, Line]
    per_tonne: dict[str, Quantity]  # direct tCO2/t each precursor was counted at, by its id
    default_share: dict[str, Decimal]  # part of each good's emissions from EU default values


@dataclass(frozen=True)
class _Average:
    direct: Quantity
    indirect: Quantity
    default: Decimal  # the part of `direct` that comes from default values, per tonne
    ids: frozenset[str]


def _in_order(steps) -> tuple[Step, ...]:
    """The same plant always in the same order, so it gives the same result and hash."""

    def by_id(items):
        return tuple(sorted(items, key=lambda i: i.id))

    ordered = []
    for s in steps:
        p = s.production
        p = replace(
            p,
            fuels=by_id(p.fuels),
            electricity=by_id(p.electricity),
            precursors=by_id(p.precursors),
            carbonates=by_id(p.carbonates),
            carbon=by_id(p.carbon),
        )
        ordered.append(Step(p, by_id(s.own)))
    return tuple(sorted(ordered, key=lambda s: s.production.id))


def _check(steps) -> None:
    seen = set()
    for s in steps:
        p = s.production
        for item in (p, *p.streams, *p.electricity, *p.precursors, *s.own):
            if item.id in seen:
                raise ValueError(f"{item.id} is in the plant twice")
            seen.add(item.id)
        for item in (*p.precursors, *s.own):
            if item.mass.to(T).value < 0:
                raise ValueError(f"{item.id}: negative value")
        for item in p.precursors:
            if not item.cn_code:
                raise ValueError(f"{item.id}: a bought precursor needs its CN code")


def _averages(steps) -> dict[str, _Average]:
    by_code = defaultdict(list)
    for s in steps:
        for p in s.production.precursors:
            by_code[p.cn_code.replace(" ", "")].append(p)
    return {code: _average(items) for code, items in by_code.items()}


def _average(items) -> _Average:
    total = sum(p.mass.to(T).value for p in items)

    def mean(of) -> Decimal:
        values = {of(p) for p in items}
        if len(values) == 1 or not total:
            return max(values)  # nothing to average, and no rounding from dividing
        return sum(p.mass.to(T).value * of(p) for p in items) / total

    return _Average(
        Quantity(mean(lambda p: p.see_direct.to(TCO2_PER_T).value), TCO2_PER_T),
        Quantity(mean(lambda p: p.see_indirect.to(TCO2_PER_T).value), TCO2_PER_T),
        mean(lambda p: Decimal(0) if p.is_actual else p.see_direct.value),
        frozenset(p.id for p in items),
    )


def _order(steps) -> list[str]:
    known = {s.production.id for s in steps}
    uses = {}
    for s in steps:
        uses[s.production.id] = [o.made_in for o in s.own]
        for o in s.own:
            if o.made_in not in known:
                raise ValueError(f"{o.id}: made in {o.made_in}, which isn't in the plant")
    try:
        return list(TopologicalSorter(uses).static_order())
    except CycleError as e:
        raise Circular(f"processes use each other's goods in a circle: {e.args[1]}") from None


def _traced(result: Result, direct: frozenset, indirect: frozenset) -> Result:
    """Add what the precursors themselves came from."""

    def add(line, ids):
        return Line(line.quantity, line.sources | ids)

    return replace(
        result,
        precursor_direct=add(result.precursor_direct, direct),
        precursor_indirect=add(result.precursor_indirect, indirect),
        see_direct=add(result.see_direct, direct),
        see_indirect=add(result.see_indirect, indirect),
        see_total=add(result.see_total, direct | indirect if result.indirect_counted else direct),
    )


def calculate_plant(steps, ruleset: RuleSet) -> PlantResult:
    steps = _in_order(steps)
    _check(steps)
    averages = _averages(steps)
    by_id = {s.production.id: s for s in steps}
    results, emissions, per_tonne, default = {}, {}, {}, {}  # default: tCO2/t, by production

    for pid in _order(steps):
        s = by_id[pid]
        counted, defaults, from_direct, from_indirect = [], Decimal(0), NONE, NONE
        traces = {}
        for p in s.production.precursors:
            a = averages[p.cn_code.replace(" ", "")]
            counted.append(replace(p, see_direct=a.direct, see_indirect=a.indirect))
            defaults += p.mass.to(T).value * a.default
            traces[p.id] = a.ids
            from_direct, from_indirect = from_direct | a.ids, from_indirect | a.ids
        for o in s.own:
            made = results[o.made_in]
            counted.append(
                Precursor(o.id, o.mass, made.see_direct.quantity, made.see_indirect.quantity, True)
            )
            defaults += o.mass.to(T).value * default[o.made_in]
            traces[o.id] = made.see_direct.sources
            from_direct |= made.see_direct.sources
            from_indirect |= made.see_indirect.sources

        production = replace(s.production, precursors=tuple(counted))
        result = _traced(calculate(production, ruleset), from_direct, from_indirect)
        results[pid] = result
        default[pid] = defaults / production.output.to(T).value
        for i in production.streams:
            emissions[i.id] = Line(Quantity(direct_emissions(i), TCO2), frozenset({i.id}))
        for p in counted:
            per_tonne[p.id] = p.see_direct
            emissions[p.id] = Line(
                Quantity(p.mass.to(T).value * p.see_direct.value, TCO2), traces[p.id] | {p.id}
            )

    payload = {"ruleset": ruleset.version, "steps": [asdict(s) for s in steps]}
    return PlantResult(
        ruleset_version=ruleset.version,
        inputs=json.loads(json.dumps(payload, default=str)),
        input_hash=hash_of(payload),
        results=results,
        emissions=emissions,
        per_tonne=per_tonne,
        default_share={
            # Carbon that stays in the steel can bring the whole below its default part.
            pid: min(default[pid] / r.see_direct.quantity.value, Decimal(1))
            if r.see_direct.quantity.value
            else Decimal(0)
            for pid, r in results.items()
        },
    )
