"""Versioned rule sets. An issued report records the version it used; never edit a
published version in place, add a new one."""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class RuleSet:
    version: str
    # CN code prefixes whose embedded emissions include indirect (electricity) emissions.
    # Goods outside these prefixes count direct emissions only; indirect is still reported.
    indirect_counted_cn_prefixes: tuple[str, ...]
    default_values: str = ""  # the file in data/ that holds them
    # (year, mark-up on default values), oldest first. The last one holds for later years too.
    mark_ups: tuple[tuple[int, Decimal], ...] = ()

    def mark_up(self, year: int) -> Decimal:
        known = [rate for start, rate in self.mark_ups if start <= year]
        if not known:
            raise ValueError(f"default values start in {self.mark_ups[0][0]}, not {year}")
        return known[-1]

    def counts_indirect(self, cn_code: str) -> bool:
        return cn_code.replace(" ", "").startswith(self.indirect_counted_cn_prefixes)


# Per Regulation (EU) 2023/956 Annex II, only cement and fertiliser goods include indirect
# emissions in the definitive period; iron/steel, aluminium and hydrogen count direct only.
# TODO(verify): confirm this list against the Official Journal text before the first paid report.
EU_2025_2547_V1 = RuleSet(
    version="eu-2025-2547-v1",
    indirect_counted_cn_prefixes=(
        "250700",  # kaolinic clays (cement sector)
        "2523",  # cement and clinker
        "2808",  # nitric acid
        "2814",  # ammonia
        "283421",  # potassium nitrate
        "3102",  # nitrogen fertilisers
        "3105",  # mixed fertilisers
    ),
)

# Checked against Annexes I and II of (EU) 2023/956 as consolidated on 2025-10-20. Version 1 missed
# iron ore pellets and sinter, which are in Annex I but not Annex II. Default values are those of
# (EU) 2025/2621 as replaced by (EU) 2026/1740, with the mark-ups for iron and steel.
EU_2025_2547_V2 = RuleSet(
    version="eu-2025-2547-v2",
    indirect_counted_cn_prefixes=("260112", *EU_2025_2547_V1.indirect_counted_cn_prefixes),
    default_values="eu-2026-1740",
    mark_ups=((2026, Decimal("0.10")), (2027, Decimal("0.20")), (2028, Decimal("0.30"))),
)

RULESETS = {r.version: r for r in (EU_2025_2547_V1, EU_2025_2547_V2)}
