"""Specific embedded emissions (SEE) of a good, following Implementing Regulation (EU) 2025/2547:

    Em_fuel      = AD x NCV x EF x OF        combustion, equation 5
    Em_carbonate = AD x EF                   equation 11, method A, conversion factor 1
    Em_carbon    = AD x CC x 3.664           mass balance, equation 12; negative for what leaves
    SEE_g   = (AttrEm_g + sum_i M_i x SEE_i) / AL_g

Direct and indirect are computed separately; the rule set decides whether indirect counts
towards the total for the good's CN code. No rounding here: presentation rounds.
"""

import hashlib
import json
from dataclasses import asdict, dataclass, field
from decimal import Decimal

from .rulesets import RuleSet
from .units import Quantity, UnitError

T, TCO2, TCO2_PER_T = "t", "tCO2", "tCO2/t"
CARBON_TO_CO2 = Decimal("3.664")  # t CO2 per t C: Annex II, point B.3.1.1, equation 9


@dataclass(frozen=True)
class Fuel:
    id: str
    amount: Quantity  # activity data: t or kg, or SCM or MMBtu for gas
    ncv: Quantity  # net calorific value: TJ/t or GJ/t, or TJ/SCM or TJ/MMBtu for gas
    emission_factor: Quantity  # tCO2/TJ or tCO2/GJ
    oxidation_factor: Decimal = Decimal(1)


@dataclass(frozen=True)
class Carbonate:
    """A rock that gives off CO2 when heated, such as limestone."""

    id: str
    mass: Quantity  # t or kg
    emission_factor: Quantity  # tCO2/t


@dataclass(frozen=True)
class Carbon:
    """Carbon in something that goes into the process, or that leaves it in the product."""

    id: str
    mass: Quantity  # t or kg of the material, not of the carbon
    content: Decimal  # t of carbon per t
    leaves: bool = False


@dataclass(frozen=True)
class Electricity:
    id: str
    consumed: Quantity  # MWh or kWh
    emission_factor: Quantity  # tCO2/MWh


@dataclass(frozen=True)
class Precursor:
    id: str
    mass: Quantity  # t or kg consumed in the process
    see_direct: Quantity  # tCO2/t
    see_indirect: Quantity  # tCO2/t
    is_actual: bool  # False = EU default value used
    cn_code: str = ""  # calculate_plant needs it, to average makers of the same code


@dataclass(frozen=True)
class Production:
    """One production process making one good in one reporting period."""

    id: str
    cn_code: str
    output: Quantity  # activity level AL, t or kg
    fuels: tuple[Fuel, ...] = ()
    electricity: tuple[Electricity, ...] = ()
    precursors: tuple[Precursor, ...] = ()
    carbonates: tuple[Carbonate, ...] = ()
    carbon: tuple[Carbon, ...] = ()

    @property
    def streams(self) -> tuple:
        """Everything the process's own direct emissions come from."""
        return (*self.fuels, *self.carbonates, *self.carbon)


@dataclass(frozen=True)
class Line:
    """A computed value and the ids of every input it came from."""

    quantity: Quantity
    sources: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class Result:
    ruleset_version: str
    input_hash: str
    direct: Line  # tCO2 from the process's own fuels and materials
    indirect: Line  # tCO2 from electricity
    precursor_direct: Line  # tCO2 carried in by precursors
    precursor_indirect: Line
    see_direct: Line  # tCO2/t
    see_indirect: Line  # tCO2/t
    see_total: Line  # tCO2/t, what the declaration uses
    indirect_counted: bool


def fuel_emissions(f: Fuel) -> Decimal:
    per = f.amount.unit if f.amount.unit in ("SCM", "MMBtu") else T
    ad = f.amount.to(per).value
    ncv = f.ncv.to(f"TJ/{per}").value
    ef = f.emission_factor.to("tCO2/TJ").value
    if not (0 <= f.oxidation_factor <= 1):
        raise ValueError(f"{f.id}: oxidation factor must be between 0 and 1")
    return ad * ncv * ef * f.oxidation_factor


def direct_emissions(stream: Fuel | Carbonate | Carbon) -> Decimal:
    if isinstance(stream, Fuel):
        return fuel_emissions(stream)
    mass = stream.mass.to(T).value
    if isinstance(stream, Carbonate):
        return mass * stream.emission_factor.to(TCO2_PER_T).value
    if not (0 <= stream.content <= 1):
        raise ValueError(f"{stream.id}: carbon content must be between 0 and 1")
    return (-1 if stream.leaves else 1) * mass * stream.content * CARBON_TO_CO2


def electricity_emissions(e: Electricity) -> Decimal:
    return e.consumed.to("MWh").value * e.emission_factor.to("tCO2/MWh").value


def _sum(items, fn) -> Line:
    items = tuple(items)
    return Line(
        Quantity(sum((fn(i) for i in items), Decimal(0)), TCO2), frozenset(i.id for i in items)
    )


def _per_tonne(total: Line, output: Quantity, output_id: str) -> Line:
    return Line(
        Quantity(total.quantity.value / output.value, TCO2_PER_T), total.sources | {output_id}
    )


def input_hash(p: Production, ruleset: RuleSet) -> str:
    return hash_of({"ruleset": ruleset.version, "production": asdict(p)})


def canonical(payload: dict) -> bytes:
    """The one way to write down what went in, so anyone can check its fingerprint."""
    return json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode()


def hash_of(payload: dict) -> str:
    return hashlib.sha256(canonical(payload)).hexdigest()


def calculate(p: Production, ruleset: RuleSet) -> Result:
    output = p.output.to(T)
    if output.value <= 0:
        raise ValueError(f"{p.id}: output must be positive")
    for item in (*p.streams, *p.electricity, *p.precursors):
        for v in asdict(item).values():
            if isinstance(v, dict) and Decimal(v["value"]) < 0:
                raise ValueError(f"{item.id}: negative value")
    for pr in p.precursors:
        for see in (pr.see_direct, pr.see_indirect):
            if see.unit != TCO2_PER_T:
                raise UnitError(f"{pr.id}: precursor SEE must be in {TCO2_PER_T}, got {see.unit}")

    direct = _sum(p.streams, direct_emissions)
    if direct.quantity.value < 0:  # Annex III, point A.3, equation 55
        direct = Line(Quantity(Decimal(0), TCO2), direct.sources)
    indirect = _sum(p.electricity, electricity_emissions)
    pre_d = _sum(p.precursors, lambda pr: pr.mass.to(T).value * pr.see_direct.value)
    pre_i = _sum(p.precursors, lambda pr: pr.mass.to(T).value * pr.see_indirect.value)

    see_d = _per_tonne(
        Line(
            Quantity(direct.quantity.value + pre_d.quantity.value, TCO2),
            direct.sources | pre_d.sources,
        ),
        output,
        p.id,
    )
    see_i = _per_tonne(
        Line(
            Quantity(indirect.quantity.value + pre_i.quantity.value, TCO2),
            indirect.sources | pre_i.sources,
        ),
        output,
        p.id,
    )
    counted = ruleset.counts_indirect(p.cn_code)
    see_total = (
        Line(
            Quantity(see_d.quantity.value + see_i.quantity.value, TCO2_PER_T),
            see_d.sources | see_i.sources,
        )
        if counted
        else see_d
    )
    return Result(
        ruleset_version=ruleset.version,
        input_hash=input_hash(p, ruleset),
        direct=direct,
        indirect=indirect,
        precursor_direct=pre_d,
        precursor_indirect=pre_i,
        see_direct=see_d,
        see_indirect=see_i,
        see_total=see_total,
        indirect_counted=counted,
    )
