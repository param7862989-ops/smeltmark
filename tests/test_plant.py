"""Hand-worked cases for a whole plant: processes that feed each other, and several makers."""

import hashlib
import json
from decimal import Decimal

import pytest

from cbam_engine import (
    EU_2025_2547_V2,
    Carbon,
    Carbonate,
    Fuel,
    OwnPrecursor,
    Precursor,
    Production,
    Step,
    calculate_plant,
    q,
)


def see(value):
    return q(value, "tCO2/t")


def fuel(id, tco2):
    """A fuel that emits this many tonnes."""
    return Fuel(id, q("1", "t"), q("1", "TJ/t"), q(tco2, "tCO2/TJ"))


def bought(id, mass, direct, actual=False, cn="72031000"):
    return Precursor(id, q(mass, "t"), see(direct), see(0), actual, cn)


def step(id, output, fuels=(), precursors=(), own=(), cn="72071114"):
    return Step(Production(id, cn, q(output, "t"), tuple(fuels), (), tuple(precursors)), tuple(own))


def run(*steps):
    return calculate_plant(steps, EU_2025_2547_V2)


def test_one_process_feeds_the_next():
    """Melting: (20 + 50 x 4.62) / 100 = 2.51. Rolling: (14 + 80 x 2.51) / 76 = 214.8 / 76."""
    melting = step("melt", "100", [fuel("f1", "20")], [bought("dri", "50", "4.62")])
    own = [OwnPrecursor("billets", q("80", "t"), "melt")]
    rolling = step("roll", "76", [fuel("f2", "14")], own=own)
    r = run(rolling, melting)  # in any order
    assert r.results["melt"].see_direct.quantity == see("2.51")
    assert r.results["roll"].precursor_direct.quantity == q("200.80", "tCO2")
    assert r.results["roll"].see_direct.quantity.value == Decimal("214.8") / 76
    assert r.emissions["billets"].quantity.value == Decimal("200.8")
    assert r.per_tonne["billets"] == see("2.51")
    # it traces back through the first process to what that was made from
    assert r.results["roll"].see_total.sources == {"f1", "f2", "dri", "billets", "melt", "roll"}
    assert r.results["melt"].see_total.sources == {"f1", "dri", "melt"}


def test_three_processes_in_a_row():
    r = run(
        step("c", "10", own=[OwnPrecursor("bc", q("10", "t"), "b")]),
        step("b", "10", own=[OwnPrecursor("ab", q("20000", "kg"), "a")]),
        step("a", "10", [fuel("f", "5")]),
    )
    assert [r.results[i].see_total.quantity.value for i in "abc"] == [
        Decimal("0.5"),
        Decimal(1),
        Decimal(1),
    ]
    assert "f" in r.results["c"].see_total.sources


def test_makers_of_one_cn_code_are_averaged_over_the_plant():
    """Article 14(2): (30 x 2 + 10 x 4) / 40 = 2.5, whichever process used which."""
    r = run(
        step("one", "30", precursors=[bought("x", "30", "2", actual=True)]),
        step(
            "two", "10", precursors=[bought("y", "10", "4"), bought("z", "10", "9", cn="72011011")]
        ),
    )
    assert r.per_tonne == {"x": see("2.5"), "y": see("2.5"), "z": see("9")}
    assert r.results["one"].see_direct.quantity.value == Decimal("2.5")
    assert r.results["two"].see_direct.quantity.value == Decimal("11.5")
    assert r.results["one"].see_direct.sources == {"one", "x", "y"}  # y's figure is in x's average


def test_goods_from_exempt_countries_pull_the_average_down():
    r = run(step("p", "40", precursors=[bought("x", "30", "4"), bought("eu", "10", "0", True)]))
    assert r.results["p"].see_direct.quantity.value == 3


def test_share_that_rests_on_default_values():
    """Melting: 20 own + 40 verified + 60 default = 120, so half. Rolling adds 30 of its own to
    all 120: 60 / 150."""
    melting = step(
        "melt",
        "100",
        [fuel("f", "20")],
        [bought("v", "20", "2", actual=True), bought("d", "20", "3", cn="72011011")],
    )
    own = [OwnPrecursor("b", q("100", "t"), "melt")]
    r = run(melting, step("roll", "100", [fuel("g", "30")], own=own))
    assert r.default_share == {"melt": Decimal("0.5"), "roll": Decimal("0.4")}
    # within one CN code the average carries both kinds
    r = run(step("p", "1", precursors=[bought("v", "1", "1", True), bought("d", "1", "3")]))
    assert r.default_share["p"] == Decimal("0.75")
    assert run(step("p", "1")).default_share["p"] == 0


def test_process_emissions_travel_to_the_next_process():
    """Melting: limestone 1 x 0.44, and carbon (10 x 0.04 - 10 x 0.01) x 3.664 = 1.0992."""
    made = Production(
        "melt",
        "72071114",
        q("10", "t"),
        carbonates=(Carbonate("stone", q("1", "t"), see("0.44")),),
        carbon=(
            Carbon("pig", q("10", "t"), Decimal("0.04")),
            Carbon("out", q("10", "t"), Decimal("0.01"), leaves=True),
        ),
    )
    r = run(Step(made), step("roll", "10", own=[OwnPrecursor("b", q("10", "t"), "melt")]))
    assert r.emissions["out"].quantity.value == Decimal("-0.3664")
    assert r.results["roll"].see_total.quantity == see("0.15392")
    assert {"stone", "pig", "out"} <= r.results["roll"].see_total.sources


def test_the_default_share_is_never_more_than_everything():
    steel = Carbon("out", q("1", "t"), Decimal("0.01"), leaves=True)
    p = Production(
        "p", "72071114", q("1", "t"), carbon=(steel,), precursors=(bought("d", "1", "3"),)
    )
    assert run(Step(p)).default_share["p"] == 1


def test_the_same_inputs_give_the_same_hash_in_any_order():
    a = step("a", "10", [fuel("f1", "5"), fuel("f2", "7")])
    b = step("b", "10", precursors=[bought("x", "1", "2"), bought("y", "2", "3")])
    flipped = step("b", "10", precursors=[bought("y", "2", "3"), bought("x", "1", "2")])
    one, two = run(a, b), run(flipped, step("a", "10", [fuel("f2", "7"), fuel("f1", "5")]))
    assert one == two
    assert one.input_hash != run(a).input_hash
    canonical = json.dumps(one.inputs, sort_keys=True, separators=(",", ":"))
    assert hashlib.sha256(canonical.encode()).hexdigest() == one.input_hash


@pytest.mark.parametrize(
    ("steps", "message"),
    [
        ([step("a", "1", own=[OwnPrecursor("x", q("1", "t"), "nobody")])], "nobody"),
        ([step("a", "1", own=[OwnPrecursor("x", q("1", "t"), "a")])], "each other"),
        (
            [
                step("a", "1", own=[OwnPrecursor("x", q("1", "t"), "b")]),
                step("b", "1", own=[OwnPrecursor("y", q("1", "t"), "a")]),
            ],
            "each other",
        ),
        ([step("a", "1"), step("a", "1")], "twice"),
        ([step("a", "1", [fuel("f", "1")]), step("b", "1", [fuel("f", "1")])], "twice"),
        ([step("a", "1", own=[OwnPrecursor("x", q("-1", "t"), "b")]), step("b", "1")], "negative"),
        ([step("a", "1", precursors=[bought("x", "1", "1", cn="")])], "CN code"),
    ],
)
def test_bad_plants_are_refused(steps, message):
    with pytest.raises(ValueError, match=message):
        run(*steps)
