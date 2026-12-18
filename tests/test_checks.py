from datetime import date
from decimal import Decimal

import pytest
from samples import PDF, add, add_process, set_role, sign_in

from capture import checks
from capture.models import ALLOYS, COAL_TYPES, ITEMS, ActivityRecord, SuppliedGood
from cbam_engine import IN_2026_V2, q, standard_fuel
from core.tenancy import tenant

pytestmark = pytest.mark.django_db

JAN, FEB, MAR = (date(2026, n, 1) for n in (1, 2, 3))
LOG, MATERIAL = "production_log", "material_invoice"


@pytest.fixture(autouse=True)
def today(monkeypatch):
    """Two months are over, and March isn't."""
    for module in ("forms", "check_views", "record_views"):
        monkeypatch.setattr(f"capture.{module}.localdate", lambda: date(2026, 3, 17))


@pytest.fixture
def plant(two_orgs):
    """A company with one furnace and a bill every number can come from."""
    org, _, user, _ = two_orgs
    return org, user, add_process(org), add(org, user)


def record(plant, month, item, quantity, unit="t", **kw):
    org, user, process, doc = plant
    values = {"process": process, "document": doc, "note": "x"} | kw
    with tenant(org.id):
        return ActivityRecord.objects.create(
            organisation=org,
            month=month,
            item=item,
            quantity=Decimal(quantity),
            unit=unit,
            confirmed_by=user,
            **values,
        )


def good_month(plant, month, used="100", made="90", **kw):
    record(plant, month, "electricity", "60000", "kWh", **kw)
    record(plant, month, "scrap", used, **kw)
    record(plant, month, "output", made, **kw)


def found(plant, year=2026) -> dict:
    with tenant(plant[0].id):
        return {f.title: f for f in checks.run(year)}


# --- missing numbers --------------------------------------------------------


def test_a_complete_year_has_nothing_to_fix(plant):
    good_month(plant, JAN)
    good_month(plant, FEB)
    assert found(plant) == {}  # and March, which isn't over, is not missing


def test_a_month_with_nothing_is_one_problem_not_three(plant):
    good_month(plant, JAN)
    (f,) = found(plant).values()
    assert (f.title, f.months, f.must_fix) == ("Nothing recorded for Melting", [FEB], True)


def test_a_stopped_month_is_settled_with_a_zero(plant):
    good_month(plant, JAN)
    record(plant, FEB, "output", "0", document=None, note="Furnace relining")
    assert found(plant) == {}


@pytest.mark.parametrize(
    ("left_out", "title", "must_fix"),
    [
        ("output", "No steel made recorded for Melting", True),
        ("scrap", "No material recorded for Melting", True),
        ("electricity", "No electricity recorded for Melting", False),
    ],
)
def test_each_missing_bill_is_named(plant, left_out, title, must_fix):
    good_month(plant, JAN)
    good_month(plant, FEB)
    with tenant(plant[0].id):
        ActivityRecord.objects.filter(month=FEB, item=left_out).delete()
    (f,) = found(plant).values()
    assert (f.title, f.months, f.must_fix) == (title, [FEB], must_fix)


def test_a_fuel_used_in_other_months_may_be_a_missing_invoice(plant):
    good_month(plant, JAN)
    good_month(plant, FEB)
    record(plant, JAN, "lpg", "2")
    (f,) = found(plant).values()
    assert (f.title, f.months, f.must_fix) == ("No LPG recorded for Melting", [FEB], False)
    record(plant, FEB, "lpg", "0", document=None, note="None used")
    assert found(plant) == {}


def test_another_type_of_coal_is_not_a_missing_invoice(plant):
    good_month(plant, JAN)
    good_month(plant, FEB)
    record(plant, JAN, "non_coking_coal", "5")
    record(plant, FEB, "lignite", "5")
    assert found(plant) == {}


@pytest.mark.parametrize(
    ("route", "must_fix"), [("sponge_iron", True), ("rolling_mill", False), ("other", None)]
)
def test_processes_that_need_fuel_are_asked_for_it(two_orgs, route, must_fix):
    org, _, user, _ = two_orgs
    plant = org, user, add_process(org, "Hot end", route), add(org, user)
    good_month(plant, JAN)
    good_month(plant, FEB)
    f = found(plant).get("No fuel recorded for Hot end")
    assert (f and f.must_fix) == must_fix
    if f:
        assert f.months == [JAN, FEB]


# --- steel against material -------------------------------------------------


@pytest.mark.parametrize(
    ("used", "made", "title"),
    [
        ("100", "100.001", "More steel than material in Melting"),
        ("100", "100", None),
        ("100", "70", None),
        ("100", "69.999", "Little steel for the material used in Melting"),
        ("100", "0", "Little steel for the material used in Melting"),
    ],
)
def test_steel_has_to_fit_the_material(plant, used, made, title):
    good_month(plant, JAN)
    good_month(plant, FEB, used, made)
    problems = found(plant)
    assert list(problems) == ([title] if title else [])
    if title:
        (fit,) = problems[title].fits
        assert (fit.month, fit.used, fit.made) == (FEB, Decimal(used), Decimal(made))
        assert problems[title].must_fix == title.startswith("More")


def test_every_material_counts_whatever_its_unit(plant):
    good_month(plant, JAN)
    good_month(plant, FEB, used="60", made="90")
    assert "More steel than material in Melting" in found(plant)
    record(plant, FEB, "limestone", "40")  # steel isn't made of limestone or electrodes
    record(plant, FEB, "electrodes", "40")
    assert "More steel than material in Melting" in found(plant)
    record(plant, FEB, "other_alloys", "40000", "kg", carbon=Decimal("0.1"))
    assert found(plant) == {}


def test_ore_and_zinc_are_not_recorded_so_they_are_not_held_against_a_process(two_orgs):
    org, _, user, _ = two_orgs
    doc = add(org, user)
    kiln = org, user, add_process(org, "Kiln", "sponge_iron"), doc
    coating = org, user, add_process(org, "Galvanising", "other"), doc
    for month in (JAN, FEB):
        record(kiln, month, "output", "50")
        record(kiln, month, "non_coking_coal", "60")
        record(kiln, month, "dolomite", "2")
        record(kiln, month, "electricity", "900", "kWh")
        good_month(coating, month, used="100", made="104")
    (f,) = found(kiln).values()
    assert (f.title, f.must_fix) == ("More steel than material in Galvanising", False)


# --- makers, coal types and evidence ----------------------------------------


def test_material_with_no_maker(plant):
    org = plant[0]
    good_month(plant, JAN)
    good_month(plant, FEB)
    e = record(plant, FEB, "sponge_iron", "10")
    (f,) = found(plant).values()
    assert (f.title, f.entries, f.must_fix) == ("Material with no maker", [e], True)
    with tenant(org.id):
        e.good = SuppliedGood.objects.create(
            organisation=org, item="sponge_iron", cn_code="72031000", maker="X", country="IN"
        )
        e.save()
    assert found(plant) == {}


def test_alloys_that_are_melted_need_their_carbon_content(plant):
    org = plant[0]
    good_month(plant, JAN)
    good_month(plant, FEB)
    e = record(plant, FEB, "other_alloys", "1")
    (f,) = found(plant).values()
    assert (f.title, f.entries, f.must_fix) == ("Alloys with no carbon content", [e], True)
    with tenant(org.id):
        ActivityRecord.objects.filter(pk=e.pk).update(carbon=0)  # zero is an answer
    assert found(plant) == {}


@pytest.mark.parametrize(
    ("route", "item", "title", "must_fix"),
    [
        ("electric_arc_furnace", "electrodes", "No electrodes recorded for Hot end", True),
        ("sponge_iron", "limestone", "No limestone or dolomite recorded for Hot end", False),
    ],
)
def test_what_a_process_can_hardly_do_without(two_orgs, route, item, title, must_fix):
    org, _, user, _ = two_orgs
    plant = org, user, add_process(org, "Hot end", route), add(org, user)
    for month in (JAN, FEB):
        good_month(plant, month)
        record(plant, month, "non_coking_coal", "5")
    (f,) = found(plant).values()
    assert (f.title, f.months, f.must_fix) == (title, [JAN, FEB], must_fix)
    record(plant, JAN, item, "1")  # bought now and then, so once a year is enough
    assert found(plant) == {}


def test_coal_with_no_type_even_in_the_current_month(plant):
    good_month(plant, JAN)
    good_month(plant, FEB)
    e = record(plant, MAR, "coal", "10")
    (f,) = found(plant).values()
    assert (f.title, f.entries, f.must_fix) == ("Coal with no type", [e], True)


def test_numbers_by_hand_need_proof(plant):
    good_month(plant, JAN)
    good_month(plant, FEB, document=None)
    (f,) = found(plant).values()
    assert (f.title, len(f.entries), f.must_fix) == ("Numbers with no document", 3, False)


def test_numbers_from_a_replaced_file(plant):
    org, user, _, doc = plant
    good_month(plant, JAN)
    good_month(plant, FEB)
    add(org, user, content=PDF + b"2", replaces=doc)
    (f,) = found(plant).values()  # the new version isn't also called unused
    assert (f.title, len(f.entries)) == ("Numbers from a file that was replaced", 6)


def test_documents_nobody_used(plant):
    org, user, _, _ = plant
    good_month(plant, JAN)
    good_month(plant, FEB)
    add(org, user, content=PDF + b"3", kind="verification_report")
    unused = add(org, user, content=PDF + b"4", kind="fuel_invoice")
    (f,) = found(plant).values()
    assert (f.documents, f.must_fix) == ([unused], False)


# --- coal types -------------------------------------------------------------


def test_every_fuel_offered_has_a_factor_in_every_unit():
    """What a person can choose must be something the engine can calculate."""
    for key, item in ITEMS.items():
        if item.kind == "fuel_invoice" and key != "coal":
            for unit in item.units:
                assert standard_fuel("x", key, q("1", unit), IN_2026_V2)
    assert "coal" not in IN_2026_V2.fuels


def form_data(process, **kw):
    return {
        "month": "2026-02-01",
        "process": str(process.id),
        "quantity": "10",
        "unit": "t",
        "note": "",
    } | kw


def test_every_material_has_a_factor_or_asks_for_its_carbon():
    for key, item in ITEMS.items():
        if item.kind == "material_invoice":
            known = key in IN_2026_V2.carbon or key in IN_2026_V2.carbonates
            assert known != (key in ALLOYS), key


@pytest.mark.parametrize(
    ("typed", "stored"),
    [("7.2", "7.2"), ("0", "0"), ("", None), ("72", "refused"), ("-1", "refused")],
)
def test_the_form_takes_an_alloys_carbon(client, plant, typed, stored):
    org, user, process, doc = plant
    sign_in(client, user, org)
    data = form_data(process, item="other_alloys", carbon=typed)
    r = client.post(f"/documents/{doc.id}/entries/", data)
    with tenant(org.id):
        saved = ActivityRecord.objects.first()
    if stored == "refused":
        assert saved is None and b'class="problem"' in r.content
    else:
        assert saved.carbon == (None if stored is None else Decimal(stored))
        page = client.get("/data/2026/2/").content
        assert (b"No carbon content given yet" in page) == (stored is None)


def test_carbon_is_kept_only_for_alloys(client, plant):
    org, user, process, doc = plant
    sign_in(client, user, org)
    data = form_data(process, item="scrap", carbon="5")
    client.post(f"/documents/{doc.id}/entries/", data)
    with tenant(org.id):
        assert ActivityRecord.objects.get().carbon is None


def test_the_form_asks_which_coal(client, plant):
    org, user, process, doc = plant
    sign_in(client, user, org)
    page = client.get(f"/documents/{doc.id}/").content
    assert all(f'value="{t}"'.encode() in page for t in COAL_TYPES)
    assert b'value="coal"' not in page
    r = client.post(f"/documents/{doc.id}/entries/", form_data(process, item="coal"))
    assert r.status_code == 200 and b"Select a valid choice" in r.content
    r = client.post(f"/documents/{doc.id}/entries/", form_data(process, item="lignite"))
    assert r.status_code == 302


def test_old_coal_is_given_its_type_not_counted_twice(client, plant):
    org, user, process, doc = plant
    old = record(plant, FEB, "coal", "10")
    sign_in(client, user, org)
    data = form_data(process, item="non_coking_coal")
    r = client.post(f"/documents/{doc.id}/entries/", data)
    assert b"already has coal, type not given" in r.content
    assert client.get(f"/data/{old.id}/").status_code == 200
    client.post(f"/data/{old.id}/", data)
    with tenant(org.id):
        assert ActivityRecord.objects.get().item == "non_coking_coal"


# --- the page ---------------------------------------------------------------


def test_the_page_shows_each_problem_and_where_it_is(client, plant):
    org, user, _, _ = plant
    good_month(plant, JAN, used="80", made="100")
    e = record(plant, JAN, "sponge_iron", "5")
    sign_in(client, user, org)
    html = client.get("/checks/").content.decode()
    assert "Fix these first" in html and "More steel than material in Melting" in html
    assert "85 t" in html and "100 t" in html
    assert 'href="/data/2026/2/"' in html and f'href="/data/{e.id}/"' in html
    assert client.get("/checks/2026/").status_code == 200
    for year in (2025, 2027):
        assert client.get(f"/checks/{year}/").status_code == 404


def test_the_page_before_and_after_there_is_anything_to_fix(client, two_orgs, plant):
    org, user, _, _ = plant
    good_month(plant, JAN)
    good_month(plant, FEB)
    sign_in(client, user, org)
    assert b"Nothing to fix" in client.get("/checks/").content
    _, b, _, ub = two_orgs
    sign_in(client, ub, b)
    assert b"Set up your plant" in client.get("/checks/").content


def test_january_has_nothing_to_look_back_on(client, plant, monkeypatch):
    for module in ("forms", "check_views"):
        monkeypatch.setattr(f"capture.{module}.localdate", lambda: date(2026, 1, 5))
    org, user, _, _ = plant
    sign_in(client, user, org)
    html = client.get("/checks/").content
    assert b"No month of 2026 is over yet" in html and b"Nothing recorded" not in html


@pytest.mark.parametrize("role", ["viewer", "verifier"])
def test_read_only_roles_are_not_sent_to_the_edit_page(client, plant, role):
    org, user, _, _ = plant
    e = record(plant, FEB, "sponge_iron", "5")
    set_role(user, role)
    sign_in(client, user, org)
    html = client.get("/checks/").content.decode()
    assert "Material with no maker" in html and f"/data/{e.id}/" not in html


def test_checks_never_show_another_companys_problems(client, two_orgs):
    a, b, ua, ub = two_orgs
    record((a, ua, add_process(a, "Secret process"), add(a, ua, "secret.pdf")), FEB, "coal", "7")
    add_process(b)
    sign_in(client, ub, b)
    html = client.get("/checks/").content
    assert b"Nothing recorded for Melting" in html
    assert b"ecret" not in html and b"Coal with no type" not in html
