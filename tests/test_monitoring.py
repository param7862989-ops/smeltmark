import hashlib
import re
from decimal import Decimal

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.utils import ProgrammingError
from samples import add_process, set_role, sign_in
from test_emissions import FEB, JAN, add_figures, add_good, calculate, plant, record, today
from test_reports import change, text_of

from capture import monitoring, reports
from capture.forms import MethodForm, ProcessPlanForm
from capture.models import (
    ITEMS,
    MEASURED,
    ActivityRecord,
    CarbonReading,
    Meter,
    MonitoringPlan,
    PlanDetails,
    Process,
    StreamMethod,
    SuppliedGood,
    YearDetails,
)
from core.models import AuditEvent
from core.tenancy import tenant

pytestmark = pytest.mark.django_db
__all__ = ["plant", "today"]  # fixtures

NO = dict.fromkeys(reports.CANNOT, False)


def describe(org, process, item, meter=None, **kw):
    values = {"source": "point", "meter": meter} | kw
    with tenant(org.id):
        return StreamMethod.objects.create(organisation=org, process=process, item=item, **values)


def fill_in(org, melting, rolling):
    with tenant(org.id):
        Process.objects.filter(pk=rolling.pk).update(cn_codes=["72142000"])
        Process.objects.update(
            description="Scrap goes in & steel comes out.",
            emission_sources="Induction furnace 1, 10 t, chimney 1\n\nLadle heater",
            joint=False,
        )
        YearDetails.objects.create(organisation=org, year=2026, own_power="none", **NO)
        PlanDetails.objects.create(
            organisation=org, **{name: f"About {name}." for name in PlanDetails.TEXTS}
        )
        scale = Meter.objects.create(
            organisation=org,
            name="Weighbridge",
            location="At the main gate",
            calibration="Stamped every year",
        )
    for process, items in (
        (melting, ("scrap", "sponge_iron", "output")),
        (rolling, ("non_coking_coal", "billets", "output")),
    ):
        for item in items:
            describe(org, process, item, scale)
    return scale


@pytest.fixture
def ready(plant):
    org, _, melting, rolling, *_ = plant
    fill_in(org, melting, rolling)
    return plant


def missing(org, year=2026):
    with tenant(org.id):
        return monitoring.missing(year)


def make(org, user, changes="", year=2026):
    with tenant(org.id):
        return monitoring.make(org, user, year, changes)


def stream(org, process, item):
    with tenant(org.id):
        rows = dict(monitoring.streams(2026))[process]
        return next(s for s in rows if s.item == item)


# --- what it contains -------------------------------------------------------


def test_the_plan_covers_every_point_of_the_template(ready):
    """(EU) 2025/2547, Annex II, point A.5 has 22 points, and point 22 runs from (a) to (h)."""
    org, user, *_ = ready
    plan, new = make(org, user)
    assert new and plan.version == 1 and plan.changes == ""
    data = plan.file.open("rb").read()
    assert data.startswith(b"%PDF-") and plan.sha256 == hashlib.sha256(data).hexdigest()
    with tenant(org.id):
        page = monitoring.html(plan)
    covered = set()
    for ref in re.findall(r'class="ref">([^<]*)<', page):
        for first, last in re.findall(r"(\d+)(?:\(\w\))?(?: to (\d+))?", ref):
            covered |= set(range(int(first), int(last or first) + 1))
    assert covered >= set(range(1, 23))
    text = text_of(plan)
    for part in (
        "for 2026",
        "Scrap goes in & steel comes out.",
        "Induction furnace 1, 10 t, chimney 1",
        "Weighbridge: At the main gate",
        "Dri Ltd",
        "CN 7203 10 00",
        "7214 20 00",
        "Tonnes of goods under the CN code",
        "About risks.",
        "Stamped every year",
        "17.09 GJ/t",
    ):
        assert part in text, part
    for letter in "abcdefgh":
        assert f"22({letter})" in text
    assert "None" not in text.replace("None. This is the first", "")


def test_it_describes_what_the_calculation_really_does(ready):
    """Every item in every kind of process: the plan's method and factors must be the run's."""
    org, user, melting, rolling, doc, good = ready
    kiln = add_process(org, "Kiln", "sponge_iron")
    with tenant(org.id):
        Process.objects.filter(pk=kiln.pk).update(cn_codes=["72031000"])
        ActivityRecord.objects.all().delete()
    makers = {"sponge_iron": good}
    for item, code in (("pig_iron", "72011011"), ("ferro_alloys", "72021120")):
        makers[item] = add_good(org, item=item, cn_code=code)
    makers["billets"] = add_good(org, item="billets", cn_code="72071114")
    for process in (melting, rolling, kiln):
        for month in (JAN, FEB):
            for item in MEASURED:
                kw = {"carbon": Decimal("1.5")} if "alloys" in item else {}
                amount = "200" if item == "output" else "40"
                unit = ITEMS[item].units[0]
                record(
                    org, user, process, doc, month, item, amount, unit, good=makers.get(item), **kw
                )
    run, _ = calculate(org, user)
    kinds = {"ncv": "standard", "content": "balance", "emission_factor": "process"}
    seen = 0
    with tenant(org.id):
        inputs = reports._inputs(run)
        for p in run.results["processes"]:
            process = Process.objects.get(pk=p["id"])
            counted = {}
            for line in p["lines"]:
                if line["good"]:
                    assert ITEMS[line["item"]].cn
                else:
                    counted[line["item"]] = reports._stream(line, inputs)
            for item in MEASURED:
                method = monitoring.method_of(process, item)
                assert bool(method) == (item in counted), (p["name"], item)
                if not method:
                    assert monitoring.factors_of(process, item) == []
                    continue
                entry = counted[item]["entries"][0]["id"]
                used = inputs.get(f"{entry}:carbon") or inputs[entry]
                assert next(kinds[k] for k in kinds if k in used) == method
                planned = {
                    (f["name"], Decimal(f["value"] or "1.5"))  # 1.5: the certificate, see above
                    for f in monitoring.factors_of(process, item)
                }
                real = {(name, value) for name, value, _ in counted[item]["factors"]}
                assert real - {("CO2 per tonne of carbon", reports.TO_CO2)} <= planned
                seen += 1
    assert seen > 40


def test_both_benchmarks_are_given_where_alloys_decide(ready):
    org, user, _, rolling, *_ = ready
    with tenant(org.id):
        Process.objects.filter(pk=rolling.pk).update(cn_codes=["72142000", "72241010"])
        goods = monitoring.contents(org, 2026)["processes"][1]["goods"]
    assert [len(g["benchmarks"]) for g in goods] == [1, 2]
    assert "with 8% or more" in text_of(make(org, user)[0])


def test_own_and_bought_precursors(ready):
    org, *_ = ready
    with tenant(org.id):
        melting, rolling = monitoring.contents(org, 2026)["processes"]
    assert [b["maker"] for b in melting["bought"]] == ["Dri Ltd"] and melting["own"] == []
    assert rolling["own"] == [{"item": "Billets or ingots", "made_in": "Melting"}]
    flow = monitoring._flow(rolling)
    assert [s["item"] for s in flow["bought"]] == ["non_coking_coal"] and flow["gives_off"]


# --- what is missing --------------------------------------------------------


def test_nothing_is_missing_when_all_is_filled_in(ready):
    assert missing(ready[0]) == {}


def test_an_empty_plan_is_told_everything(two_orgs):
    org, *_ = two_orgs
    assert list(missing(org)) == ["plant"]
    add_process(org)
    found = missing(org)
    assert set(found) == {"processes", "measuring", "details", "year"}
    assert found["measuring"] == ["Steel made, Melting: how it is measured."]
    assert len(found["details"]) == len(PlanDetails.TEXTS) and len(found["year"]) == 7


@pytest.mark.parametrize("name", list(reports.CANNOT))
def test_a_method_the_calculation_lacks_stops_the_plan(ready, name):
    org, user, *_ = ready
    change(org, YearDetails, **{name: True})
    assert missing(org) == {"cannot": [reports.CANNOT[name]]}
    with pytest.raises(monitoring.NotReady):
        make(org, user)


@pytest.mark.parametrize(
    "values, said",
    [
        ({"route": "other"}, "has the route Other"),
        ({"cn_codes": ["72071114"]}, "made in Melting and Rolling"),  # Article 4(1) and (6)
        ({"cn_codes": ["73151190"]}, "CBAM doesn't cover CN 7315 11 90"),
        ({"cn_codes": ["72142001"]}, "Check all 8 digits"),
        ({"cn_codes": ["26011200"]}, "also counts electricity"),
    ],
)
def test_processes_the_plan_cannot_describe(ready, values, said):
    org, _, _, rolling, *_ = ready
    with tenant(org.id):
        Process.objects.filter(pk=rolling.pk).update(**values)
    assert len(missing(org)["cannot"]) == 1 and said in missing(org)["cannot"][0]


def test_entries_that_say_too_little(ready):
    org, user, melting, rolling, doc, _ = ready
    record(org, user, rolling, doc, FEB, "coal", "1")
    with tenant(org.id):
        ActivityRecord.objects.filter(process=melting, good__isnull=False).update(good=None)
    assert missing(org)["checks"] == [
        "Some coal doesn't say which type it is.",
        "Some sponge iron doesn't say who made it.",
    ]
    with tenant(org.id):
        ActivityRecord.objects.filter(item="coal").delete()
        SuppliedGood.objects.update(cn_code="72039999")
        ActivityRecord.objects.filter(item="sponge_iron").update(good=SuppliedGood.objects.get())
    assert "no benchmark for Sponge iron" in missing(org)["checks"][0]


def test_something_new_needs_a_description(ready):
    org, user, _, rolling, doc, _ = ready
    record(org, user, rolling, doc, FEB, "lpg", "1")
    assert missing(org) == {"measuring": ["LPG, Rolling: how it is measured."]}


def test_a_shared_bill_must_say_how_it_is_divided(ready):
    org, user, melting, _, doc, _ = ready
    describe(org, melting, "non_coking_coal", split="By hours run")
    record(org, user, melting, doc, FEB, "non_coking_coal", "1")
    assert missing(org) == {
        "measuring": [
            (
                "Non-coking coal (steam coal), Rolling: how a bill shared with another process is "
                "divided."
            )
        ]
    }


def test_laboratory_readings_need_a_sampling_plan(ready):
    org, user, melting, _, doc, _ = ready
    with tenant(org.id):
        CarbonReading.objects.create(
            organisation=org,
            process=melting,
            item="output",
            sample="H1",
            carbon=Decimal("0.2"),
            first=JAN,
            last=FEB,
            lab="Test House",
            lab_type="accredited",
            accreditation="TC-1",
            method="ISO 15350",
            document=doc,
            confirmed_by=user,
        )
    assert missing(org) == {
        "measuring": ["Steel made, Melting: the sampling plan for its laboratory analyses."]
    }
    with tenant(org.id):
        StreamMethod.objects.filter(process=melting, item="output").update(sampling="One per heat")
    text = text_of(make(org, user)[0])
    assert "One per heat" in text and "ISO/IEC 17025, TC-1" in text


# --- versions ---------------------------------------------------------------


def test_a_change_needs_a_reason_and_is_kept_on_record(ready):
    org, user, *_ = ready
    first, _ = make(org, user)
    assert make(org, user) == (first, False)
    change(org, Meter, location="By the furnace")
    with pytest.raises(monitoring.NeedsReason):
        make(org, user)
    second, new = make(org, user, "Moved the scale on 3 March, because the gate was rebuilt.")
    assert new and second.version == 2
    text = text_of(second)
    assert "By the furnace" in text and text.count("Moved the scale") == 2
    assert "First monitoring plan" in text
    assert "By the furnace" not in text_of(first)
    with tenant(org.id):
        assert AuditEvent.objects.filter(action="plan.make").count() == 2


def test_a_supplier_report_or_another_sample_does_not_change_the_plan(ready):
    org, user, _, _, doc, good = ready
    plan, _ = make(org, user)
    add_figures(org, user, good, doc, "1.9")
    with tenant(org.id):
        assert monitoring.is_current(plan, org)


def test_next_years_plan_starts_from_this_years(ready, monkeypatch):
    org, user, melting, *_ = ready
    make(org, user)
    with tenant(org.id):
        YearDetails.objects.create(organisation=org, year=2027, own_power="none", **NO)
        rows = dict(monitoring.streams(2027))[melting]
    assert [(s.item, s.recorded) for s in rows] == [
        ("scrap", False),
        ("sponge_iron", False),
        ("output", False),
    ]
    with pytest.raises(monitoring.NeedsReason):
        make(org, user, year=2027)
    assert make(org, user, "A new year.", 2027)[0].version == 1


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE capture_monitoringplan SET version = 9",
        "DELETE FROM capture_monitoringplan",
        "TRUNCATE capture_monitoringplan CASCADE",
    ],
)
def test_plans_are_never_changed_or_deleted(ready, sql):
    org, user, *_ = ready
    make(org, user)
    with (
        tenant(org.id),
        pytest.raises(DatabaseError, match="never changed"),
        transaction.atomic(),
        connection.cursor() as c,
    ):
        c.execute("SET CONSTRAINTS ALL IMMEDIATE")
        c.execute(sql)


def test_tenants_cannot_see_or_write_each_others_plans(client, ready, two_orgs):
    org, user, melting, *_ = ready
    _, other, _, stranger = two_orgs
    plan, _ = make(org, user)
    with tenant(org.id):
        meter = Meter.objects.get()
    tables = {
        "capture_monitoringplan": 1,
        "capture_meter": 1,
        "capture_streammethod": 6,
        "capture_plandetails": 1,
    }
    with connection.cursor() as c:
        for table, rows in tables.items():
            for who, count in ((org.id, rows), (other.id, 0), (None, 0)):  # no tenant: no rows
                with tenant(who):
                    c.execute(f"SELECT count(*) FROM {table}")
                    assert c.fetchone()[0] == count
    with (
        tenant(org.id),
        pytest.raises(ProgrammingError, match="row-level security"),
        transaction.atomic(),
    ):
        Meter.objects.create(organisation=other, name="x", location="x", calibration="x")
    sign_in(client, stranger, other)
    for url in (
        f"/plan/{plan.id}/file/",
        f"/plan/2026/meters/{meter.id}/",
        f"/plan/2026/processes/{melting.id}/",
        f"/plan/2026/processes/{melting.id}/scrap/",
        f"/plan/2026/add/?process={melting.id}&item=scrap",
    ):
        assert client.get(url).status_code == 404, url
    for url in (f"meters/{meter.id}/remove/", f"processes/{melting.id}/scrap/remove/"):
        assert client.post(f"/plan/2026/{url}").status_code == 404
    # Another company's meter can't be picked, either.
    theirs = add_process(other, "Theirs")
    html = client.post(
        f"/plan/2026/processes/{theirs.id}/output/", {"source": "point", "meter": str(meter.id)}
    ).content
    assert b"Select a valid choice" in html


# --- the forms --------------------------------------------------------------


def method_form(org, process, item="scrap", **values):
    with tenant(org.id):
        form = MethodForm(
            values,
            instance=StreamMethod(process=process, item=item),
            stream=monitoring.Stream(process, item, False, False, None, []),
        )
        form.is_valid()
        return form


def test_each_way_of_measuring_asks_its_own_questions(ready):
    org, _, melting, *_ = ready
    with tenant(org.id):
        meter = str(Meter.objects.get().pk)

    def wrong(**values):
        return set(method_form(org, melting, **values).errors)

    assert wrong() == {"source"}
    assert wrong(source="point") == {"meter"}
    assert wrong(source="point", meter=meter) == set()
    assert wrong(source="batch", meter=meter) == {"stock"}
    assert wrong(source="invoice") == {"stock", "why"}
    assert wrong(source="invoice", stock="Counted", why="none_here") == set()
    assert wrong(source="theirs", meter=meter, why="cost") == {"justification"}
    assert wrong(source="theirs", meter=meter, why="better", justification="Cert") == set()
    assert wrong(source="point", meter=meter, split="घंटे") == {"split"}


def test_answers_that_no_longer_matter_are_dropped(ready):
    org, _, melting, *_ = ready
    with tenant(org.id):
        meter = str(Meter.objects.get().pk)
    old = {"stock": "x", "why": "cost", "justification": "x"}
    data = method_form(org, melting, source="point", meter=meter, **old).cleaned_data
    assert (data["stock"], data["why"], data["justification"]) == ("", "", "")
    data = method_form(
        org, melting, source="invoice", meter=meter, stock="x", why="none_here"
    ).cleaned_data
    assert data["meter"] is None


def test_what_is_made_is_never_measured_by_a_supplier(ready):
    org, _, melting, *_ = ready
    form = method_form(org, melting, "output", source="invoice", stock="x", why="none_here")
    assert "source" in form.errors


@pytest.mark.parametrize(
    "codes, error",
    [
        ("", "Enter the CN code"),
        ("7207 11 14", "sells or passes on"),
        ("73151190", "cover CN 7315 11 90"),
        ("7203 10 00", None),
    ],
)
def test_iron_or_steel_used_up_inside_a_process(ready, codes, error):
    org, _, melting, *_ = ready
    with tenant(org.id):
        form = ProcessPlanForm({"joint": "True", "joint_codes": codes}, instance=melting)
        assert form.is_valid() == (error is None)
        assert error is None or error in str(form.errors)
        unasked = ProcessPlanForm({"joint": "False", "joint_codes": codes}, instance=melting)
        unasked.is_valid()
    assert unasked.cleaned_data.get("joint_codes", []) == []


# --- the pages --------------------------------------------------------------


def test_fill_in_the_plan_and_make_it(client, plant):
    org, user, melting, rolling, *_ = plant
    with tenant(org.id):
        Process.objects.filter(pk=rolling.pk).update(cn_codes=["72142000"])
        YearDetails.objects.create(organisation=org, year=2026, own_power="generator", **NO)
    sign_in(client, user, org)
    html = client.get("/plan/").content.decode()
    assert "What the plan still needs" in html and "/make/" not in html
    assert html.count("unconfirmed") == 6

    def send(url, **data):
        return client.post(f"/plan/2026/{url}", data, follow=True).content.decode()

    scale = {"name": "Weighbridge", "location": "Gate", "calibration": "Yearly"}
    assert "Weighbridge saved." in send("meters/add/", **scale)
    assert "already one with this name" in send("meters/add/", **scale)
    with tenant(org.id):
        meter = Meter.objects.get()
    for process, items in (
        (melting, ("scrap", "sponge_iron", "output")),
        (rolling, ("non_coking_coal", "billets", "output")),
    ):
        about = {"description": "x", "emission_sources": "Furnace", "joint": "False"}
        assert f"{process} saved." in send(f"processes/{process.id}/", **about)
        for item in items:
            url = f"processes/{process.id}/{item}/"
            assert client.get(f"/plan/2026/{url}").status_code == 200
            assert "saved." in send(url, source="point", meter=meter.id, split="By hours")
    assert "Plant and controls saved." in send(
        "details/", **dict.fromkeys(PlanDetails.TEXTS, "Text")
    )
    html = client.get("/plan/").content.decode()
    assert "still needs" not in html and "unconfirmed" not in html
    assert "Monitoring plan 2026, version 1 made." in send("make/")
    assert "Nothing has changed since version 1." in send("make/", changes="x")
    assert "still used in the plan" in send(f"meters/{meter.id}/remove/")
    send(f"meters/{meter.id}/", **scale | {"location": "Moved"})
    html = client.get("/plan/").content.decode()
    assert "no longer matches" in html and "What changed, when, and why?" in html
    assert "This field is required" in send("make/")
    assert "in English letters" in send("make/", changes="बदला")
    assert "version 2 made" in send("make/", changes="It moved.")
    with tenant(org.id):
        plan = MonitoringPlan.objects.first()
        assert AuditEvent.objects.filter(action="method.add").count() == 6
    response = client.get(f"/plan/{plan.id}/file/")
    assert "no-store" in response["Cache-Control"]
    assert "Monitoring plan 2026 v2.pdf" in response["Content-Disposition"]
    assert "with generators on fossil fuel" in text_of(plan)


def test_describe_something_before_it_is_used(client, ready):
    org, user, melting, *_ = ready
    sign_in(client, user, org)
    html = client.get(f"/plan/2026/add/?process={melting.id}&item=diesel", follow=True)
    assert b"Diesel, Melting" in html.content
    url = f"/plan/2026/processes/{melting.id}/diesel/"
    client.post(url, {"source": "invoice", "stock": "Tank dip", "why": "none_here"})
    assert b"Nothing recorded in 2026 yet" in client.get("/plan/").content
    assert "Tank dip" in text_of(make(org, user)[0])
    client.post(f"{url}remove/")
    assert b"Tank dip" not in client.get("/plan/").content
    assert stream_gone(org, melting, "diesel")
    for bad in ("process=x&item=diesel", f"process={melting.id}&item=electricity", ""):
        assert client.get(f"/plan/2026/add/?{bad}").status_code == 404
    assert client.get(f"/plan/2026/processes/{melting.id}/electricity/").status_code == 404
    assert client.get("/plan/2025/").status_code == 404


def stream_gone(org, process, item):
    with tenant(org.id):
        return all(s.item != item for s in dict(monitoring.streams(2026))[process])


@pytest.mark.parametrize("role", ["viewer", "verifier"])
def test_read_only_roles_can_open_the_plan_but_not_change_it(client, ready, role):
    org, user, melting, *_ = ready
    plan, _ = make(org, user)
    set_role(user, role)
    sign_in(client, user, org)
    html = client.get("/plan/").content.decode()
    assert "Version 1" in html and "Weighbridge" in html and "About risks." in html
    assert "/make/" not in html and ">Edit<" not in html and "Add a meter" not in html
    assert client.get(f"/plan/{plan.id}/file/").status_code == 200
    with tenant(org.id):
        meter = Meter.objects.get()
    for url in (
        "make/",
        "details/",
        "meters/add/",
        f"meters/{meter.id}/",
        f"meters/{meter.id}/remove/",
        f"processes/{melting.id}/",
        f"processes/{melting.id}/scrap/",
        f"processes/{melting.id}/scrap/remove/",
    ):
        assert client.post(f"/plan/2026/{url}").status_code == 403, url


def test_a_plant_with_nothing_in_it_still_opens(client, two_orgs):
    org, _, user, _ = two_orgs
    sign_in(client, user, org)
    assert b"Set up the plant and its processes first." in client.get("/plan/").content
    assert client.post("/plan/2026/make/").status_code == 302
    add_process(org)
    assert b"1 still to describe" in client.get("/plan/").content


def test_editing_a_process_keeps_what_the_plan_says_about_it(client, ready):
    org, user, melting, *_ = ready
    sign_in(client, user, org)
    values = {"name": "Melting", "route": "induction_furnace", "cn_codes": "72071114"}
    client.post(f"/plant/processes/{melting.id}/", values)
    with tenant(org.id):
        melting.refresh_from_db()
        assert melting.joint is False and melting.description
