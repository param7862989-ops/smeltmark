"""Standard factors for the fuels a small Indian steel plant burns and the materials it melts.

Annex II, point B.5.2 of (EU) 2025/2547 says which standard value to use: the one in the country's
latest national inventory (type II) if there is one, and only otherwise the table in the
regulation (type I). India's inventory has its own values for coal and uses the IPCC 2006 defaults
for liquid and gaseous fuels, which are also what the regulation's table prints. It has none for the
carbon in steelmaking materials: its section 4.4.1 reports iron and steel as "included elsewhere",
with the fuels. So those come from the regulation's own tables.

Once a plant's report has used a set, never edit it: add a new one.
"""

from dataclasses import dataclass, field
from decimal import Decimal

from .calc import CARBON_TO_CO2, Carbon, Carbonate, Fuel
from .units import Quantity, UnitError, q

TABLE_1 = "(EU) 2025/2547, Annex II, point G, Table 1 (IPCC 2006)"
TABLE_3 = "(EU) 2025/2547, Annex II, point G, Table 3"
TABLE_5 = "(EU) 2025/2547, Annex II, point G, Table 5 (IPCC 2006)"
INDIA_COAL = (
    "India, Fourth Biennial Update Report (December 2024), Table 2.8, iron and steel; "
    "India's National Inventory Document of 30 April 2026, section 3.2.5.1, keeps this method"
)
PPAC_WEIGHT = "PPAC Ready Reckoner 2025-26, Table 9.2 (Ministry of Petroleum and Natural Gas)"
PPAC_GAS = "PPAC Ready Reckoner 2025-26, Table 9.5 (net heat is 90% of gross)"

# Gas is sold by gross heat; the method needs net heat.
NET_OF_GROSS = Decimal("0.9")
TJ_PER_MMBTU = Decimal("0.00105505585262")  # the international Btu, 1055.05585262 J
TJ_PER_SCM = Decimal(10000) * Decimal("4.1868E-9")  # 10,000 kcal of 4.1868 kJ


@dataclass(frozen=True)
class FuelFactor:
    ncv: tuple[Quantity, ...]  # net heat per tonne or, for gas, per unit it is sold in
    emission_factor: Quantity
    sources: tuple[str, ...]
    kl_per_tonne: Decimal | None = None  # for fuels sold by the litre


@dataclass(frozen=True)
class FactorSet:
    version: str
    fuels: dict[str, FuelFactor]
    carbon: dict[str, Decimal] = field(default_factory=dict)  # t of carbon per t: TABLE_5
    carbonates: dict[str, Quantity] = field(default_factory=dict)  # pure rock: TABLE_3


def _coal(ncv: str, carbon: str) -> FuelFactor:
    """The inventory prints GJ per tonne of coal, and tonnes of carbon (not CO2) per TJ."""
    return FuelFactor(
        (q(ncv, "GJ/t"),), q(Decimal(carbon) * CARBON_TO_CO2, "tCO2/TJ"), (INDIA_COAL,)
    )


IN_2026_V1 = FactorSet(
    version="in-2026-v1",
    fuels={
        "coking_coal": _coal("23.66", "25.55"),
        "non_coking_coal": _coal("17.09", "26.39"),
        "lignite": _coal("9.8", "28.9"),
        "furnace_oil": FuelFactor(  # "residual fuel oil" in the table
            (q("40.4", "GJ/t"),), q("77.4", "tCO2/TJ"), (TABLE_1, PPAC_WEIGHT), Decimal("1.0424")
        ),
        "diesel": FuelFactor(
            (q("43.0", "GJ/t"),), q("74.1", "tCO2/TJ"), (TABLE_1, PPAC_WEIGHT), Decimal("1.2100")
        ),
        "lpg": FuelFactor((q("47.3", "GJ/t"),), q("63.1", "tCO2/TJ"), (TABLE_1,)),
        "natural_gas": FuelFactor(
            (
                q(TJ_PER_MMBTU * NET_OF_GROSS, "TJ/MMBtu"),
                q(TJ_PER_SCM * NET_OF_GROSS, "TJ/SCM"),
            ),
            q("56.1", "tCO2/TJ"),
            (TABLE_1, PPAC_GAS),
        ),
    },
)

# Adds what the metal, the electrodes and the fluxes give off.
IN_2026_V2 = FactorSet(
    version="in-2026-v2",
    fuels=IN_2026_V1.fuels,
    carbon={
        "scrap": Decimal("0.0109"),
        "billets": Decimal("0.0109"),  # they are steel
        "steel": Decimal("0.0109"),
        "iron_scrap": Decimal("0.0409"),
        "pig_iron": Decimal("0.0409"),
        "sponge_iron": Decimal("0.0191"),
        "electrodes": Decimal("0.8188"),
        "charge_carbon": Decimal("0.8297"),
        "petroleum_coke": Decimal("0.8706"),
    },
    carbonates={
        "limestone": q("0.440", "tCO2/t"),  # CaCO3
        "dolomite": q("0.477", "tCO2/t"),  # CaMg(CO3)2, by the general formula under the table
    },
)

FACTOR_SETS = {s.version: s for s in (IN_2026_V1, IN_2026_V2)}


def standard_fuel(id: str, fuel: str, amount: Quantity, factors: FactorSet) -> Fuel:
    """A fuel as it was billed, ready to calculate with standard factors."""
    try:
        factor = factors.fuels[fuel]
    except KeyError:
        raise ValueError(f"{id}: no standard factor for {fuel} in {factors.version}") from None
    if amount.unit in ("L", "kL") and factor.kl_per_tonne:
        amount = Quantity(amount.to("kL").value / factor.kl_per_tonne, "t")
    sold_by = "t" if amount.unit == "kg" else amount.unit
    for ncv in factor.ncv:
        if ncv.unit.endswith(f"/{sold_by}"):
            return Fuel(id, amount, ncv, factor.emission_factor)
    raise UnitError(f"{id}: no official way to turn {amount.unit} of {fuel} into heat")


def standard_carbon(
    id: str, material: str, mass: Quantity, factors: FactorSet, leaves: bool = False
) -> Carbon:
    if material not in factors.carbon:
        raise ValueError(f"{id}: no standard carbon content for {material} in {factors.version}")
    return Carbon(id, mass, factors.carbon[material], leaves)


def measured_carbon(id: str, mass: Quantity, percents, leaves: bool = False) -> Carbon:
    """From laboratory analyses, in %. Every analysis made counts, so it is their average:
    (EU) 2025/2547, Annex II, point B.5.4."""
    if not percents:
        raise ValueError(f"{id}: no analysis of its carbon")
    return Carbon(id, mass, sum(percents, Decimal(0)) / len(percents) / 100, leaves)


def standard_carbonate(id: str, rock: str, mass: Quantity, factors: FactorSet) -> Carbonate:
    if rock not in factors.carbonates:
        raise ValueError(f"{id}: no standard factor for {rock} in {factors.version}")
    return Carbonate(id, mass, factors.carbonates[rock])
