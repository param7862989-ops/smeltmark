import hashlib
import json
from datetime import date
from decimal import Decimal

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.utils import ProgrammingError
from samples import add, add_process, set_role, sign_in

from capture import emissions
from capture.models import ActivityRecord, CalculationRun, SuppliedGood, SupplierFigures
from core.models import AuditEvent
from core.tenancy import tenant

pytestmark = pytest.mark.django_db

JAN, FEB, MAR = (date(2026, n, 1) for n in (1, 2, 3))


@pytest.fixture(autouse=True)
def today(monkeypatch):
    """January and February are over, and March isn't."""
    set_today(monkeypatch, date(2026, 3, 17))


def set_today(monkeypatch, day):
    for module in ("forms", "check_views", "record_views", "emission_views"):
        monkeypatch.setattr(f"capture.{module}.localdate", lambda: day)


def record(org, user, process, doc, month, item, quantity, unit="t", **kw):
    with tenant(org.id):
        return ActivityRecord.objects.create(
            organisation=org,
            process=process,
            document=doc,
            month=month,
            item=item,
            quantity=Decimal(quantity),
            unit=unit,
            confirmed_by=user,
            **kw,
        )


def add_good(org, **kw):
    values = {"item": "sponge_iron", "cn_code": "72031000", "maker": "Dri Ltd", "country": "IN"}
    with tenant(org.id):
        return SuppliedGood.objects.create(organisation=org, **(values | kw))


def add_figures(org, user, good, doc, direct, year=2026):
    with tenant(org.id):
        return SupplierFigures.objects.create(
            organisation=org,
            good=good,
            year=year,
            direct=Decimal(direct),
            verifier="TUV",
            document=doc,
            confirmed_by=user,
        )


@pytest.fixture
def plant(two_orgs):
    """Melting makes billets from scrap and bought sponge iron; Rolling rolls them, burning coal.

    Over January and February, by hand:
      Melting: 100 t sponge iron at India's default, 4.2 + 10% = 4.62 -> 462 t CO2
               462 / 200 t made = 2.31 per tonne
      Rolling: 20 t non-coking coal x 17.09 GJ/t x 26.39 tC/TJ x 3.664 = 33.049653728
               160 t of Melting's billets x 2.31 = 369.6
               (33.049653728 + 369.6) / 152 t made = 2.649010879789...
    """
    org, _, user, _ = two_orgs
    melting, rolling = add_process(org), add_process(org, "Rolling", "rolling_mill")
    doc, good = add(org, user), add_good(org)
    for m in (JAN, FEB):
        record(org, user, melting, doc, m, "electricity", "60000", "kWh")
        record(org, user, melting, doc, m, "scrap", "65")
        record(org, user, melting, doc, m, "sponge_iron", "50", good=good)
        record(org, user, melting, doc, m, "output", "100")
        record(org, user, rolling, doc, m, "electricity", "9000", "kWh")
        record(org, user, rolling, doc, m, "non_coking_coal", "10000", "kg")
        record(org, user, rolling, doc, m, "billets", "80", made_in=melting)
        record(org, user, rolling, doc, m, "output", "76")
    return org, user, melting, rolling, doc, good


def calculate(org, user, year=2026):
    with tenant(org.id):
        return emissions.calculate(org, user, year)


def refusals(org, user, year=2026):
    with pytest.raises(emissions.Refused) as e:
        calculate(org, user, year)
    return e.value.problems


def results(run):
    return {p["name"]: p for p in run.results["processes"]}


# --- the numbers ------------------------------------------------------------


def test_the_whole_plant_by_hand(plant):
    org, user, *_ = plant
    run, new = calculate(org, user)
    assert new and (run.year, run.through, run.whole_year) == (2026, FEB, False)
    assert (run.ruleset, run.factors) == ("eu-2025-2547-v2", "in-2026-v1")
    assert [p["name"] for p in run.results["processes"]] == ["Melting", "Rolling"]
    melting, rolling = results(run).values()
    assert Decimal(melting["per_tonne"]) == Decimal("2.31")
    coal, billets = rolling["lines"]
    assert Decimal(coal["emissions"]) == Decimal("33.049653728")
    assert Decimal(billets["emissions"]) == Decimal("369.6")
    assert Decimal(rolling["emissions"]) == Decimal("402.649653728")
    assert Decimal(rolling["per_tonne"]) == Decimal("402.649653728") / 152
    # everything but the coal comes from a default value
    assert Decimal(melting["default_share"]) == 1
    share = Decimal("369.6") / Decimal("402.649653728")
    assert abs(Decimal(rolling["default_share"]) - share) < Decimal("1e-20")


def test_every_line_names_its_basis_and_its_documents(plant):
    org, user, *_, doc, _ = plant
    melting, rolling = results(calculate(org, user)[0]).values()
    (sponge,) = melting["lines"]  # scrap and electricity bring nothing
    assert "EU default value for India" in sponge["basis"]
    assert sponge["references"] == [
        "(EU) 2026/1740: 4.200 for CN 7203, plus the 10% mark-up for 2026"
    ]
    assert [e["month"] for e in sponge["entries"]] == ["2026-01-01", "2026-02-01"]
    assert {e["document"] for e in sponge["entries"]} == {str(doc.id)}
    assert "Biennial Update Report" in rolling["lines"][0]["references"][0]
    assert rolling["lines"][1]["maker"] == "Melting"


def test_verified_figures_replace_the_default_for_their_year_only(plant):
    org, user, *_, doc, good = plant
    add_figures(org, user, good, doc, "9", year=2027)
    assert "default" in results(calculate(org, user)[0])["Melting"]["lines"][0]["basis"]
    add_figures(org, user, good, doc, "1.5")
    melting = results(calculate(org, user)[0])["Melting"]
    assert Decimal(melting["per_tonne"]) == Decimal("0.75")
    assert "verified by TUV" in melting["lines"][0]["basis"]
    assert melting["lines"][0]["report"] == str(doc.id) and melting["default_share"] == "0"


def test_goods_from_exempt_countries_count_as_zero_whatever_their_report_says(plant):
    org, user, *_, doc, good = plant
    add_figures(org, user, good, doc, "1.5")
    with tenant(org.id):
        SuppliedGood.objects.update(country="DE")
    melting = results(calculate(org, user)[0])["Melting"]
    assert Decimal(melting["per_tonne"]) == 0
    assert "Made in Germany" in melting["lines"][0]["basis"]


def test_makers_of_one_code_are_averaged(plant):
    """100 t at 4.62 and 50 t at 1.65: 544.5 / 150 = 3.63 for both."""
    org, user, melting, _, doc, _ = plant
    other = add_good(org, maker="Better Ltd")
    add_figures(org, user, other, doc, "1.65")
    record(org, user, melting, doc, FEB, "sponge_iron", "50", good=other)
    lines = results(calculate(org, user)[0])["Melting"]["lines"]
    assert [Decimal(line["rate"]) for line in lines] == [Decimal("3.63")] * 2
    assert sum(Decimal(line["emissions"]) for line in lines) == Decimal("544.5")
    assert all("Article 14(2)" in line["references"][-1] for line in lines)


def test_months_that_are_not_over_are_left_out(plant):
    org, user, _, rolling, doc, _ = plant
    before = calculate(org, user)[0]
    record(org, user, rolling, doc, MAR, "non_coking_coal", "500")
    assert calculate(org, user) == (before, False)


def test_what_is_not_recorded_yet_is_said(plant):
    melting, rolling = results(calculate(*plant[:2])[0]).values()
    assert "carbon in scrap" in melting["left_out"] and melting["too_low_from"] == []
    assert rolling["left_out"] == "" and rolling["too_low_from"] == ["Melting"]


# --- refusing ---------------------------------------------------------------


def test_anything_that_must_be_fixed_stops_it(plant):
    org, user, _, rolling, doc, _ = plant
    record(org, user, rolling, doc, FEB, "coal", "5")
    assert refusals(org, user) == ["Coal with no type"]
    with tenant(org.id):
        assert not CalculationRun.objects.exists()


def test_a_code_without_a_default_value_stops_it(plant):
    org, user, *_ = plant
    with tenant(org.id):
        SuppliedGood.objects.update(cn_code="72079999")
    (problem,) = refusals(org, user)
    assert "no default value" in problem and "7207 99 99" in problem


def test_processes_that_feed_each_other_stop_it(plant):
    org, user, melting, rolling, doc, _ = plant
    record(org, user, melting, doc, FEB, "billets", "1", made_in=rolling)
    (problem,) = refusals(org, user)
    assert "each use what the other made" in problem


def test_steel_from_a_process_that_made_none_stops_it(two_orgs):
    org, _, user, _ = two_orgs
    melting, rolling = add_process(org), add_process(org, "Rolling", "rolling_mill")
    doc = add(org, user)
    for m in (JAN, FEB):
        record(org, user, melting, doc, m, "output", "0")
        record(org, user, rolling, doc, m, "billets", "80", made_in=melting)
        record(org, user, rolling, doc, m, "output", "76")
        record(org, user, rolling, doc, m, "lpg", "1")
    (problem,) = refusals(org, user)
    assert "made in Melting, which has no steel made" in problem
    # fuel burned with nothing made can't be shared over anything
    record(org, user, melting, doc, FEB, "diesel", "100", "L")
    assert any("made no steel" in p for p in refusals(org, user))


def test_a_stopped_process_is_simply_not_there(plant):
    org, user, *_, doc, _ = plant
    idle = add_process(org, "Old kiln", "other")
    for m in (JAN, FEB):
        record(org, user, idle, doc, m, "output", "0")
    assert list(results(calculate(org, user)[0])) == ["Melting", "Rolling"]


def test_pellets_stop_it_because_they_count_electricity(plant):
    org, user, melting, *_ = plant
    with tenant(org.id):
        melting.cn_codes = ["72071114", "26011200"]
        melting.save()
    (problem,) = refusals(org, user)
    assert "pellets" in problem


def test_nothing_to_calculate(two_orgs, monkeypatch):
    org, _, user, _ = two_orgs
    assert refusals(org, user) == ["No steel made is recorded for 2026 yet."]
    set_today(monkeypatch, date(2026, 1, 5))
    assert refusals(org, user) == ["No month of 2026 is over yet."]


# --- the record of a run ----------------------------------------------------


def test_the_same_numbers_give_the_same_run(plant):
    org, user, _, rolling, doc, _ = plant
    first, _ = calculate(org, user)
    assert calculate(org, user) == (first, False)
    e = record(org, user, rolling, doc, FEB, "lpg", "1")
    second, new = calculate(org, user)
    assert new and second.input_hash != first.input_hash
    with tenant(org.id):
        e.delete()
    third, new = calculate(org, user)  # back to the old numbers: a new run, the old fingerprint
    assert new and third.input_hash == first.input_hash and third.results == first.results


def test_a_stored_run_can_be_checked_and_stays_as_it_was(plant):
    org, user, *_ = plant
    run = calculate(org, user)[0]
    with tenant(org.id):
        ActivityRecord.objects.filter(item="sponge_iron").delete()
        stored = CalculationRun.objects.get(pk=run.pk)
        event = AuditEvent.objects.get(action="emissions.calculate")
    assert stored.results == run.results
    canonical = json.dumps(stored.inputs, sort_keys=True, separators=(",", ":"))
    assert hashlib.sha256(canonical.encode()).hexdigest() == stored.input_hash
    assert event.details["input_hash"] == stored.input_hash
    assert event.details["per_tonne"]["Melting"] == results(run)["Melting"]["per_tonne"]


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE capture_calculationrun SET year = 2020",
        "DELETE FROM capture_calculationrun",
        "TRUNCATE capture_calculationrun",
    ],
)
def test_runs_are_never_changed_or_deleted(plant, sql):
    org, user, *_ = plant
    calculate(org, user)
    with (
        tenant(org.id),
        pytest.raises(DatabaseError, match="never changed"),
        transaction.atomic(),
        connection.cursor() as c,
    ):
        c.execute("SET CONSTRAINTS ALL IMMEDIATE")
        c.execute(sql)


def test_tenants_cannot_see_or_write_each_others_runs(client, plant, two_orgs):
    org, user, *_ = plant
    _, other, _, stranger = two_orgs
    run = calculate(org, user)[0]
    with connection.cursor() as c:
        for who, count in ((org.id, 1), (other.id, 0)):
            with tenant(who):
                c.execute("SELECT count(*) FROM capture_calculationrun")
                assert c.fetchone()[0] == count
        c.execute("SELECT count(*) FROM capture_calculationrun")  # no tenant set: fail closed
        assert c.fetchone()[0] == 0
    with (
        tenant(org.id),
        pytest.raises(ProgrammingError, match="row-level security"),
        transaction.atomic(),
    ):
        run.pk, run._state.adding, run.organisation = None, True, other
        run.save()
    sign_in(client, stranger, other)
    with tenant(org.id):
        run_id = CalculationRun.objects.get().id
    assert client.get(f"/emissions/runs/{run_id}/").status_code == 404
    assert b"Melting" not in client.get("/emissions/").content


# --- the page ---------------------------------------------------------------


def test_calculate_and_read_the_page(client, plant):
    org, user, *_, doc, _ = plant
    sign_in(client, user, org)
    assert b"Not calculated yet" in client.get("/emissions/").content
    html = client.post("/emissions/2026/calculate/", follow=True).content.decode()
    assert "Calculated 2026 up to February" in html
    assert "<strong>2.31</strong>" in html and "<strong>2.64901</strong>" in html
    assert "calculate again once December is in" in html and "Not the final figure" in html
    assert f'href="/documents/{doc.id}/"' in html
    html = client.post("/emissions/2026/calculate/", follow=True).content
    assert b"Nothing has changed" in html


def test_the_page_says_when_the_numbers_have_moved_on(client, plant):
    org, user, _, rolling, doc, _ = plant
    old = calculate(org, user)[0]
    sign_in(client, user, org)
    warning = b"numbers have changed since"
    assert warning not in client.get("/emissions/").content
    record(org, user, rolling, doc, FEB, "lpg", "1")
    assert warning in client.get("/emissions/").content
    calculate(org, user)
    assert warning not in client.get("/emissions/").content
    assert b"older calculation" in client.get(f"/emissions/runs/{old.id}/").content
    record(org, user, rolling, doc, FEB, "coal", "1")
    html = client.get("/emissions/").content
    assert b"calculated again yet" in html and b"Coal with no type" in html


def test_a_blocked_year_shows_why_and_makes_nothing(client, two_orgs):
    org, _, user, _ = two_orgs
    add_process(org)
    sign_in(client, user, org)
    html = client.post("/emissions/2026/calculate/", follow=True).content
    assert b"Nothing recorded for Melting" in html and b'action="/emissions/2026' not in html
    for year in (2025, 2027):
        assert client.get(f"/emissions/{year}/").status_code == 404
        assert client.post(f"/emissions/{year}/calculate/").status_code == 404
    assert client.get("/emissions/2026/calculate/").status_code == 405


@pytest.mark.parametrize("role", ["viewer", "verifier"])
def test_read_only_roles_can_look_but_not_calculate(client, plant, role):
    org, user, *_ = plant
    calculate(org, user)
    set_role(user, role)
    sign_in(client, user, org)
    html = client.get("/emissions/").content
    assert b"2.31" in html and b"calculate/" not in html
    assert client.post("/emissions/2026/calculate/").status_code == 403
