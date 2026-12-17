"""Versioned rule sets. An issued report records the version it used; never edit a
published version in place, add a new one."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RuleSet:
    version: str
    # CN code prefixes whose embedded emissions include indirect (electricity) emissions.
    # Goods outside these prefixes count direct emissions only; indirect is still reported.
    indirect_counted_cn_prefixes: tuple[str, ...]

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

RULESETS = {r.version: r for r in (EU_2025_2547_V1,)}
