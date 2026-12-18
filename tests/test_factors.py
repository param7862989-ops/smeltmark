"""Official factors and default values. Expected numbers are worked by hand from the printed ones."""

import csv
from decimal import Decimal
from pathlib import Path

import pytest

import cbam_engine
from cbam_engine import (
    EU_2025_2547_V1,
    EU_2025_2547_V2,
    IN_2026_V1,
    IN_2026_V2,
    Production,
    UnitError,
    calculate,
    default_value,
    q,
    standard_carbon,
    standard_carbonate,
    standard_fuel,
)

V2 = EU_2025_2547_V2


def burned(fuel, amount, unit):
    f = standard_fuel("f", fuel, q(amount, unit), IN_2026_V1)
    made = Production("p", "72071114", q("1", "t"), fuels=(f,))
    return calculate(made, V2).direct.quantity.value


# --- fuels ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fuel", "amount", "unit", "tonnes_co2"),
    [
        # 1.2100 kL of diesel weighs 1 t: 0.0430 TJ/t x 74.1 t/TJ
        ("diesel", "1.21", "kL", "3.1863"),
        ("diesel", "1210", "L", "3.1863"),
        # 1.0424 kL of furnace oil weighs 1 t: 0.0404 x 77.4
        ("furnace_oil", "1.0424", "kL", "3.12696"),
        ("furnace_oil", "1", "t", "3.12696"),
        # 0.0473 x 63.1
        ("lpg", "1000", "kg", "2.98463"),
        # 100 t x 0.01709 TJ/t x (26.39 tC/TJ x 3.664)
        ("non_coking_coal", "100", "t", "165.24826864"),
        # 0.02366 x (25.55 x 3.664) and 0.0098 x (28.9 x 3.664)
        ("coking_coal", "1", "t", "2.214935632"),
        ("lignite", "1", "t", "1.03771808"),
        # 1,000 MMBtu x 1.05505585262 GJ, 90% of it net, x 56.1 t/TJ
        ("natural_gas", "1000", "MMBtu", "53.2697699987838"),
        # 25,200 SCM x 10,000 kcal x 4.1868 kJ, 90% of it net, x 56.1 t/TJ
        ("natural_gas", "25200", "SCM", "53.270666064"),
    ],
)
def test_standard_fuels(fuel, amount, unit, tonnes_co2):
    assert burned(fuel, amount, unit) == Decimal(tonnes_co2)


@pytest.mark.parametrize(
    ("fuel", "unit"),
    [("lpg", "L"), ("non_coking_coal", "kL"), ("natural_gas", "kg"), ("diesel", "SCM")],
)
def test_a_unit_without_an_official_conversion_stops_the_run(fuel, unit):
    with pytest.raises(UnitError):
        burned(fuel, "1", unit)


def test_an_unknown_fuel_is_refused():
    with pytest.raises(ValueError, match="no standard factor"):
        standard_fuel("f", "rice_husk", q("1", "t"), IN_2026_V1)


def test_every_factor_says_where_it_came_from():
    for name, factor in IN_2026_V1.fuels.items():
        assert factor.sources, name


# --- carbon and carbonates ---------------------------------------------------


@pytest.mark.parametrize(
    ("material", "content"),
    [  # (EU) 2025/2547, Annex II, point G, Table 5
        ("sponge_iron", "0.0191"),
        ("electrodes", "0.8188"),
        ("charge_carbon", "0.8297"),
        ("petroleum_coke", "0.8706"),
        ("pig_iron", "0.0409"),
        ("iron_scrap", "0.0409"),
        ("scrap", "0.0109"),
        ("billets", "0.0109"),
        ("steel", "0.0109"),
    ],
)
def test_carbon_contents(material, content):
    c = standard_carbon("c", material, q("5", "t"), IN_2026_V2)
    assert (c.content, c.mass, c.leaves) == (Decimal(content), q("5", "t"), False)


def test_carbonates():
    """Dolomite is CaMg(CO3)2. Table 3's formula: 2 x 44.009 / (40.078 + 24.305 + 2 x 60.008)"""
    stone = standard_carbonate("c", "limestone", q("1", "t"), IN_2026_V2)
    assert stone.emission_factor == q("0.440", "tCO2/t")
    by_formula = (
        2 * Decimal("44.009") / (Decimal("40.078") + Decimal("24.305") + 2 * Decimal("60.008"))
    )
    dolomite = standard_carbonate("c", "dolomite", q("1", "t"), IN_2026_V2).emission_factor
    assert dolomite.value == round(by_formula, 3)


def test_the_second_factor_set_only_adds_to_the_first():
    assert IN_2026_V2.fuels == IN_2026_V1.fuels
    assert not IN_2026_V1.carbon and not IN_2026_V1.carbonates  # published, so never changed
    for make, unknown in ((standard_carbon, "ferro_alloys"), (standard_carbonate, "lime")):
        with pytest.raises(ValueError, match="no standard"):
            make("x", unknown, q("1", "t"), IN_2026_V2)


# --- default values for bought-in materials ----------------------------------


@pytest.mark.parametrize(
    ("cn_code", "country", "year", "used", "listed", "value"),
    [
        ("72031000", "IN", 2026, ("IN", "7203"), "4.200", "4.6200"),
        ("7203 10 00", "IN", 2027, ("IN", "7203"), "4.200", "5.0400"),
        ("72031000", "IN", 2028, ("IN", "7203"), "4.200", "5.4600"),
        ("72031000", "IN", 2031, ("IN", "7203"), "4.200", "5.4600"),
        ("72071114", "IN", 2026, ("IN", "72071114"), "4.270", "4.6970"),
        # India's table shows a dash for this one, so "Other countries" applies.
        ("72024910", "IN", 2026, ("other", "720249"), "2.870", "3.1570"),
        # Bhutan has no table.
        ("72031000", "BT", 2026, ("other", "7203"), "1.325", "1.4575"),
        # Nobody knows where it was made: Annex IV.
        ("72011011", None, 2026, ("unknown", "7201"), "7.920", "8.7120"),
    ],
)
def test_default_values(cn_code, country, year, used, listed, value):
    d = default_value(cn_code, country, year, V2)
    assert (d.country, d.cn_code) == used
    assert d.listed == q(listed, "tCO2/t")
    assert d.value == q(value, "tCO2/t")


@pytest.mark.parametrize("country", ["DE", "FR", "IS", "LI", "NO", "CH"])
def test_goods_from_the_eu_and_exempt_countries_count_as_zero(country):
    assert default_value("72031000", country, 2026, V2).value == q("0", "tCO2/t")


@pytest.mark.parametrize(
    ("cn_code", "year", "problem"),
    [
        ("72044910", 2026, "no default value"),  # scrap
        ("72022100", 2026, "no default value"),  # ferro-silicon
        ("26011200", 2026, "no default value"),  # pellets: see defaults.py
        ("7203", 2026, "8 digits"),
        ("72031000", 2025, "2026"),
    ],
)
def test_default_values_are_never_guessed(cn_code, year, problem):
    with pytest.raises(ValueError, match=problem):
        default_value(cn_code, "IN", year, V2)


def test_the_first_rule_set_has_no_default_values():
    with pytest.raises(ValueError, match="eu-2025-2547-v1"):
        default_value("72031000", "IN", 2026, EU_2025_2547_V1)


def test_the_table_agrees_with_itself():
    """The EU prints the worst country's value for each code again in Annex IV, so a row that was
    misread or lost would break this."""
    path = Path(cbam_engine.__file__).parent / "data" / "eu-2026-1740.csv"
    worst, unknown = {}, {}
    for row in csv.DictReader(path.open()):
        value = Decimal(row["total"])
        if row["country"] == "unknown":
            unknown[row["cn"]] = value
        else:
            worst[row["cn"]] = max(value, worst.get(row["cn"], value))
    assert len(unknown) == 199
    assert unknown == worst


# --- the second rule set ------------------------------------------------------


def test_iron_ore_pellets_count_electricity_from_the_second_rule_set():
    assert V2.counts_indirect("2601 12 00")
    assert not V2.counts_indirect("2601 11 00")  # plain ore
    assert not V2.counts_indirect("7207 11 14")
    assert V2.counts_indirect("3102 10 10")
    assert not EU_2025_2547_V1.counts_indirect("2601 12 00")  # published, so never changed
