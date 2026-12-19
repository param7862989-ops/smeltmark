"""The EU's default emissions for a bought-in steel material whose maker has no verified figures.

`data/eu-2026-1740.csv` is Annexes I and IV of (EU) 2025/2621 as replaced by (EU) 2026/1740,
which applies from 1 January 2026: the iron and steel codes in chapters 72 and 73, total emissions
in t CO2e per tonne, before the mark-up. `country` is an ISO code, "other" (Other countries and
territories) or "unknown" (Annex IV). `route` is the production route behind the value, which free
allocation (`allocation.py`) needs. A dash in the act means "use Other countries", so those rows are
left out here.

For these goods total emissions are direct emissions only. Iron ore pellets (2601 12 00) also count
electricity, and the act does not say how their marked-up total splits into the two. They are left
out until a plant needs them.
"""

import csv
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from pathlib import Path

from .rulesets import RuleSet
from .units import Quantity, q

# Goods from the Union, and from the countries in Annex III, point 1 of (EU) 2023/956, count as
# zero: Annex III, point B of (EU) 2025/2547.
# fmt: off
EXEMPT = frozenset({
    "AT", "BE", "BG", "CY", "CZ", "DE", "DK", "EE", "ES", "FI", "FR", "GR", "HR", "HU",
    "IE", "IT", "LT", "LU", "LV", "MT", "NL", "PL", "PT", "RO", "SE", "SI", "SK",
    "CH", "IS", "LI", "NO",
})
# fmt: on


@dataclass(frozen=True)
class DefaultValue:
    country: str  # whose row it is: the good's own country, "other" or "unknown"
    cn_code: str  # the row's code, often shorter than the good's
    listed: Quantity  # as the act prints it
    value: Quantity  # with the year's mark-up: what the calculation uses


@cache
def _routes(name: str) -> dict[tuple[str, str], str]:
    with (Path(__file__).parent / "data" / f"{name}.csv").open(newline="") as f:
        return {(row["country"], row["cn"]): row["route"] for row in csv.DictReader(f)}


def default_route(cn_code: str, country: str, ruleset: RuleSet) -> str:
    """The production route behind a default value, such as C, or C/F where the act gives two."""
    code, routes = cn_code.replace(" ", ""), _routes(ruleset.default_values)
    keys = ((origin, code[:digits]) for origin in (country, "other") for digits in (8, 6, 4))
    return next((routes[key] for key in keys if key in routes), "")


@cache
def _table(name: str) -> dict[tuple[str, str], Decimal]:
    with (Path(__file__).parent / "data" / f"{name}.csv").open(newline="") as f:
        return {(row["country"], row["cn"]): Decimal(row["total"]) for row in csv.DictReader(f)}


def default_value(cn_code: str, country: str | None, year: int, ruleset: RuleSet) -> DefaultValue:
    """`country` is the ISO code of where the good was made, or None if nobody can say."""
    if not ruleset.default_values:
        raise ValueError(f"rule set {ruleset.version} has no default values")
    code = cn_code.replace(" ", "")
    if len(code) != 8 or not code.isdigit():
        raise ValueError(f"a CN code has 8 digits, got {cn_code}")
    mark_up = ruleset.mark_up(year)
    table = _table(ruleset.default_values)
    for origin in (country, "other") if country else ("unknown",):
        for digits in (8, 6, 4):  # the act lists whole groups of codes by their first digits
            listed = table.get((origin, code[:digits]))
            if listed is None:
                continue
            if country in EXEMPT:
                return DefaultValue(country, code[:digits], q(0, "tCO2/t"), q(0, "tCO2/t"))
            return DefaultValue(
                origin, code[:digits], q(listed, "tCO2/t"), q(listed * (1 + mark_up), "tCO2/t")
            )
    raise ValueError(f"no default value for CN {code}")
