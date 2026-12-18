"""Pure-Python CBAM emissions engine. No database, web or LLM code may be imported here."""

from .calc import Electricity, Fuel, Line, Precursor, Production, Result, calculate
from .defaults import DefaultValue, default_value
from .factors import FACTOR_SETS, IN_2026_V1, FactorSet, standard_fuel
from .plant import Circular, OwnPrecursor, PlantResult, Step, calculate_plant
from .rulesets import EU_2025_2547_V1, EU_2025_2547_V2, RULESETS, RuleSet
from .units import Quantity, UnitError, q

__all__ = [
    "EU_2025_2547_V1",
    "EU_2025_2547_V2",
    "FACTOR_SETS",
    "IN_2026_V1",
    "RULESETS",
    "Circular",
    "DefaultValue",
    "Electricity",
    "FactorSet",
    "Fuel",
    "Line",
    "OwnPrecursor",
    "PlantResult",
    "Precursor",
    "Production",
    "Quantity",
    "Result",
    "RuleSet",
    "Step",
    "UnitError",
    "calculate",
    "calculate_plant",
    "default_value",
    "q",
    "standard_fuel",
]
