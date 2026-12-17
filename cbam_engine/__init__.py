"""Pure-Python CBAM emissions engine. No database, web or LLM code may be imported here."""

from .calc import Electricity, Fuel, Line, Precursor, Production, Result, calculate
from .rulesets import EU_2025_2547_V1, RULESETS, RuleSet
from .units import Quantity, UnitError, q

__all__ = [
    "EU_2025_2547_V1",
    "RULESETS",
    "Electricity",
    "Fuel",
    "Line",
    "Precursor",
    "Production",
    "Quantity",
    "Result",
    "RuleSet",
    "UnitError",
    "calculate",
    "q",
]
