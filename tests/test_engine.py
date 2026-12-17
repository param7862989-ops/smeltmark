"""Hand-worked cases. TODO: add golden cases from the Commission's published worked examples."""

from decimal import Decimal

import pytest

from cbam_engine import (
    EU_2025_2547_V1,
    Electricity,
    Fuel,
    Precursor,
    Production,
    UnitError,
    calculate,
    q,
)

COAL = Fuel("fuel-coal", q("100", "t"), q("25.8", "GJ/t"), q("94.6", "tCO2/TJ"))
POWER = Electricity("bill-mar", q("41200", "kWh"), q("0.716", "tCO2/MWh"))
SPONGE = Precursor("pre-dri", q("50", "t"), q("2.0", "tCO2/t"), q("0.3", "tCO2/t"), is_actual=False)


def billets(**kw):
    base = {
        "id": "prod-1",
        "cn_code": "7207 11 14",
        "output": q("150", "t"),
        "fuels": (COAL,),
        "electricity": (POWER,),
        "precursors": (SPONGE,),
    }
    return Production(**(base | kw))


def test_steel_billets_direct_only():
    r = calculate(billets(), EU_2025_2547_V1)
    # 100 t x 0.0258 TJ/t x 94.6 tCO2/TJ x 1
    assert r.direct.quantity.value == Decimal("244.068")
    # 41.2 MWh x 0.716
    assert r.indirect.quantity.value == Decimal("29.4992")
    assert r.precursor_direct.quantity.value == Decimal("100.0")
    assert r.precursor_indirect.quantity.value == Decimal("15.0")
    assert r.see_direct.quantity.value == Decimal("344.068") / Decimal(150)
    assert r.see_indirect.quantity.value == Decimal("44.4992") / Decimal(150)
    # steel counts direct emissions only
    assert not r.indirect_counted
    assert r.see_total == r.see_direct
    assert r.see_total.quantity.unit == "tCO2/t"


def test_fertiliser_counts_indirect():
    r = calculate(billets(cn_code="3102 10 10"), EU_2025_2547_V1)
    assert r.indirect_counted
    assert r.see_total.quantity.value == r.see_direct.quantity.value + r.see_indirect.quantity.value


def test_every_output_traces_to_its_inputs():
    r = calculate(billets(), EU_2025_2547_V1)
    assert r.direct.sources == {"fuel-coal"}
    assert r.indirect.sources == {"bill-mar"}
    assert r.see_direct.sources == {"fuel-coal", "pre-dri", "prod-1"}
    assert r.see_indirect.sources == {"bill-mar", "pre-dri", "prod-1"}


def test_unit_conversions_give_same_result():
    kg = billets(
        output=q("150000", "kg"),
        fuels=(Fuel("fuel-coal", q("100000", "kg"), q("0.0258", "TJ/t"), q("0.0946", "tCO2/GJ")),),
    )
    assert (
        calculate(kg, EU_2025_2547_V1).see_direct.quantity.value
        == calculate(billets(), EU_2025_2547_V1).see_direct.quantity.value
    )


def test_oxidation_factor_applies():
    f = Fuel("f", q("10", "t"), q("1", "TJ/t"), q("1", "tCO2/TJ"), Decimal("0.98"))
    r = calculate(billets(fuels=(f,), precursors=()), EU_2025_2547_V1)
    assert r.direct.quantity.value == Decimal("9.80")


def test_same_inputs_same_hash_and_result():
    a, b = calculate(billets(), EU_2025_2547_V1), calculate(billets(), EU_2025_2547_V1)
    assert a == b
    assert a.input_hash != calculate(billets(output=q("151", "t")), EU_2025_2547_V1).input_hash


def test_no_inputs_is_zero():
    r = calculate(billets(fuels=(), electricity=(), precursors=()), EU_2025_2547_V1)
    assert r.see_total.quantity.value == 0


@pytest.mark.parametrize(
    "bad",
    [
        {"fuels": (Fuel("f", q("1", "MWh"), q("1", "TJ/t"), q("1", "tCO2/TJ")),)},
        {"electricity": (Electricity("e", q("1", "t"), q("1", "tCO2/MWh")),)},
        {"output": q("150", "MWh")},
        {"precursors": (Precursor("p", q("1", "t"), q("1", "kgCO2/kWh"), q("0", "tCO2/t"), True),)},
    ],
)
def test_wrong_units_stop_the_run(bad):
    with pytest.raises(UnitError):
        calculate(billets(**bad), EU_2025_2547_V1)


@pytest.mark.parametrize(
    "bad",
    [
        {"output": q("0", "t")},
        {"fuels": (Fuel("f", q("-1", "t"), q("1", "TJ/t"), q("1", "tCO2/TJ")),)},
        {"fuels": (Fuel("f", q("1", "t"), q("1", "TJ/t"), q("1", "tCO2/TJ"), Decimal("1.1")),)},
    ],
)
def test_invalid_values_rejected(bad):
    with pytest.raises(ValueError):
        calculate(billets(**bad), EU_2025_2547_V1)


def test_floats_rejected():
    with pytest.raises(TypeError):
        q(1.5, "t")
