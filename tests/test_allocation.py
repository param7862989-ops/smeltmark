from decimal import Decimal

import pytest

from cbam_engine import EU_2025_2547_V2
from cbam_engine.allocation import (
    EU_2025_2620_V1,
    Bought,
    Good,
    Process,
    _table,
    allocate,
    default_benchmark,
    process_benchmark,
)
from cbam_engine.defaults import _routes
from cbam_engine.goods import category

RULES = EU_2025_2620_V1
TABLE = _table(RULES.benchmarks)


def D(text):
    return Decimal(text)


def run(*processes, year=2026):
    return allocate(processes, year, EU_2025_2547_V2)


# --- the table --------------------------------------------------------------


def test_every_steel_code_has_both_columns_and_is_a_cbam_good():
    codes = {cn for cn, _ in TABLE}
    assert len(codes) == 477 and len(TABLE) == 2 * 477
    assert all(category(cn) for cn in codes)


def test_scrap_and_sponge_iron_share_their_process_benchmark():
    for (_, column), cell in TABLE.items():
        if column == "A":
            assert cell.get("D") == cell.get("E") and cell.get("G") == cell.get("H")


def test_every_default_route_is_in_the_table():
    """Whatever the country, exactly one benchmark fits each code it has a default value for."""
    countries = {c for c, _ in _routes(EU_2025_2547_V2.default_values)} - {"unknown"}
    for cn in {cn for cn, _ in TABLE}:
        for country in countries:
            assert default_benchmark(cn, country, 2026, EU_2025_2547_V2, RULES).value >= 0


@pytest.mark.parametrize(
    "cn, alloys, year, value, route",
    [
        ("72071114", "1", 2026, "0.065", "E"),
        ("72142000", "1", 2026, "0.038", ""),
        ("72249002", "7.9", 2026, "0.100", "H"),
        ("72249002", "8", 2026, "0.128", "J"),
        ("72021120", "0", 2027, "1.361", ""),
        ("72021120", "0", 2028, "1.277", ""),
        ("72031000", "0", 2026, "0.295", ""),
    ],
)
def test_process_benchmarks_as_the_journal_prints_them(cn, alloys, year, value, route):
    found = process_benchmark(Good(cn, D(1), D(alloys)), year, RULES)
    assert (found.value, found.route) == (D(value), route)


@pytest.mark.parametrize(
    "cn, country, year, value, route",
    [
        ("72031000", "IN", 2026, "0.397", ""),
        ("72071114", "IN", 2026, "1.364", "C"),  # the EU assumes blast furnaces for India
        ("72249002", "IN", 2026, "1.577", "F"),
        ("72249002", "IN", 2028, "1.409", "F"),
    ],
)
def test_default_benchmarks_follow_the_countrys_route(cn, country, year, value, route):
    found = default_benchmark(cn, country, year, EU_2025_2547_V2, RULES)
    assert (found.value, found.route) == (D(value), route)


# --- the calculation --------------------------------------------------------


def test_a_plant_by_hand():
    """Melting: 0.975 x 0.065 = 0.063375. 100 t sponge iron at 0.975 x 0.397 = 0.387075 over
    200 t made = 0.1935375. Together 0.2569125.
    Rolling: 0.975 x 0.038 = 0.03705, and 160 t of billets x 0.2569125 over 152 t made."""
    melting = Process("m", (Good("72071114", D(200)),), (Bought("72031000", "IN", D(100)),))
    rolling = Process("r", (Good("72142000", D(152)),), own=(("m", D(160)),))
    goods, bought = run(melting, rolling)
    assert bought == {"72031000": D("0.387075")}
    billet, bar = goods["m", "72071114"], goods["r", "72142000"]
    assert (billet.process, billet.precursors, billet.total) == (
        D("0.063375"),
        D("0.1935375"),
        D("0.2569125"),
    )
    assert bar.total == D("0.03705") + 160 * D("0.2569125") / 152


def test_the_factor_falls_each_year():
    steel = Process("m", (Good("72071114", D(1)),))
    for year, factor in ((2026, "0.975"), (2027, "0.95"), (2030, "0.515")):
        assert run(steel, year=year)[0]["m", "72071114"].total == D(factor) * D("0.065")
    with pytest.raises(ValueError, match="2031"):
        run(steel, year=2031)


def test_makers_of_one_code_are_averaged_over_the_plant():
    """Article 4: 100 t at 0.387075 and 50 t verified at 0.3 -> 53.7075 / 150 = 0.35805."""
    melting = Process(
        "m",
        (Good("72071114", D(100)),),
        (
            Bought("72031000", "IN", D(100)),
            Bought("72031000", "IN", D(50), verified=D("0.3")),
        ),
    )
    assert run(melting)[1] == {"72031000": D("0.35805")}


def test_goods_of_one_process_have_their_own_benchmark():
    """Billets at 0.065 and forged ones at 0.330; the next process gets their average by weight."""
    melting = Process("m", (Good("72071114", D(300)), Good("72071190", D(100))))
    rolling = Process("r", (Good("72142000", D(1)),), own=(("m", D(1)),))
    goods, _ = run(melting, rolling)
    assert goods["m", "72071190"].total == D("0.975") * D("0.330")
    average = D("0.975") * (300 * D("0.065") + 100 * D("0.330")) / 400
    assert goods["r", "72142000"].precursors == average


def test_exempt_countries_bring_nothing():
    melting = Process("m", (Good("72071114", D(1)),), (Bought("72031000", "DE", D(1)),))
    assert run(melting)[0]["m", "72071114"].precursors == 0


def test_a_code_without_a_benchmark_is_an_error():
    with pytest.raises(ValueError, match="no CBAM benchmark"):
        run(Process("m", (Good("72079999", D(1)),)))
