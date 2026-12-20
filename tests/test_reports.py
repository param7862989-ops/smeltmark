import hashlib
import re
from copy import deepcopy
from datetime import date
from decimal import Decimal

import pypdfium2 as pdfium
import pytest
from django.db import DatabaseError, connection, transaction
from django.db.utils import ProgrammingError
from samples import add, add_process, set_role, sign_in
from test_emissions import FEB, add_figures, add_good, calculate, plant, record, set_today, today

from capture import reports
from capture.forms import InstallationForm
from capture.models import (
    ActivityRecord,
    EmissionsReport,
    GoodDetails,
    Installation,
    SuppliedGood,
    SupplierFigures,
    YearDetails,
)
from cbam_engine.goods import CATEGORIES, category
from core.models import AuditEvent
from core.tenancy import tenant

pytestmark = pytest.mark.django_db
__all__ = ["plant", "today"]  # fixtures

NO = dict.fromkeys(reports.CANNOT, False)


def fill_in(org, melting, rolling):
    """Everything the report needs that isn't a monthly number."""
    with tenant(org.id):
        Installation.objects.update(
            address="Plot 4, GIDC, Bhavnagar 364001, Gujarat, India",
            unlocode="INBHU",
            latitude=Decimal("21.764468"),
            longitude=Decimal("72.151930"),
            operator_registration="U27100GJ2004PTC012345",
            operator_address="12 Station Road, Bhavnagar",
        )
        YearDetails.objects.create(
            organisation=org, year=2026, own_power="none", gaps="None & none <b>", **NO
        )
        for process in (melting, rolling):
            GoodDetails.objects.create(
                organisation=org,
                year=2026,
                process=process,
                cn_code="72071114",
                manganese=Decimal("0.65"),
                chromium=Decimal("0.1"),
                nickel=Decimal(0),
                other_alloys=Decimal("0.2"),
                pre_consumer=Decimal(30),
            )


@pytest.fixture
def ready(plant):
    org, user, melting, rolling, *_ = plant
    fill_in(org, melting, rolling)
    calculate(org, user)
    return plant


def missing(org, year=2026):
    with tenant(org.id):
        return reports.missing(year)


def make(org, user, year=2026):
    with tenant(org.id):
        return reports.make(org, user, year)


def text_of(report, summary=False):
    file = report.summary_file if summary else report.file
    pdf = pdfium.PdfDocument(file.open("rb").read())
    return " ".join(" ".join(p.get_textpage().get_text_range().split()) for p in pdf)


def change(org, model, **values):
    with tenant(org.id):
        model.objects.update(**values)


# --- what the regulation asks for -------------------------------------------


@pytest.mark.parametrize(
    "code, name",
    [
        ("7207 11 14", "Crude steel"),
        ("72142000", "Iron or steel products"),
        ("72031000", "Direct reduced iron"),
        ("72011011", "Pig iron"),
        ("72021120", "Ferro-manganese"),
        ("73261990", "Iron or steel products"),
    ],
)
def test_a_code_has_its_category(code, name):
    assert category(code).name == name


def test_codes_outside_cbam_have_none():
    for code in ("73151190", "72042100", "72022110", "26011100"):  # chain, scrap, FeSi, ore
        assert category(code) is None
    starts = [cn for c in CATEGORIES for cn in c.cn]
    assert len(starts) == len(set(starts))


# --- what is missing --------------------------------------------------------


def test_nothing_is_missing_when_all_is_filled_in(ready):
    assert missing(ready[0]) == {}


def test_an_empty_plant_is_told_everything(plant):
    org, user, *_ = plant
    assert missing(org)["emissions"] == ["2026 hasn't been calculated yet."]
    calculate(org, user)
    found = missing(org)
    assert len(found["plant"]) == 4 and "emissions" not in found
    assert sum("Not answered" in m for m in found["year"]) == 7
    assert any("7207 11 14 from Melting: manganese" in m for m in found["year"])
    with pytest.raises(reports.NotReady):
        make(org, user)


@pytest.mark.parametrize("name", list(reports.CANNOT))
def test_what_the_calculation_cannot_do_stops_the_report(ready, name):
    org, user, *_ = ready
    change(org, YearDetails, **{name: True})
    assert missing(org) == {"cannot": [reports.CANNOT[name]]}
    with pytest.raises(reports.NotReady):
        make(org, user)


def test_own_electricity(ready):
    org, *_ = ready
    change(org, YearDetails, own_power="other")
    assert missing(org) == {"cannot": [reports.CANNOT_POWER]}
    change(org, YearDetails, own_power="generator")
    assert "How much electricity" in missing(org)["year"][0]
    change(org, YearDetails, own_power_mwh=12)
    assert missing(org) == {}
    change(org, YearDetails, own_power_mwh=139)  # 138 MWh is recorded as used
    assert "more electricity than" in missing(org)["year"][0]


def test_an_outdated_or_unfinished_figure_stops_the_report(ready):
    org, user, melting, rolling, doc, _ = ready
    record(org, user, rolling, doc, FEB, "lpg", "1")
    assert "Something has changed" in missing(org)["emissions"][0]
    with tenant(org.id):
        melting.route = "other"
        melting.save()
    calculate(org, user)
    assert len(missing(org)["emissions"]) == 2  # Melting, and Rolling that uses its steel


def test_a_changed_detail_that_the_report_prints_needs_a_new_calculation(ready):
    org, *_ = ready
    change(org, SuppliedGood, maker="Renamed Ltd")
    assert "Something has changed" in missing(org)["emissions"][0]


def test_a_code_outside_cbam_stops_the_report(ready):
    org, user, _, rolling, *_ = ready
    with tenant(org.id):
        rolling.cn_codes = ["73151190"]
        rolling.save()
    calculate(org, user)
    assert "CN 7315 11 90" in missing(org)["cannot"][0]


# --- tonnes of each CN code -------------------------------------------------


def two_codes(org, process):
    with tenant(org.id):
        process.cn_codes = ["72142000", "72139110"]
        process.save()


def test_steel_is_split_by_cn_code(ready):
    org, user, _, rolling, *_ = ready
    two_codes(org, rolling)
    calculate(org, user)
    assert missing(org)["checks"] == ["Some steel made in Rolling has no CN code."]
    with tenant(org.id):
        a, b = ActivityRecord.objects.filter(process=rolling, item="output")
        ActivityRecord.objects.filter(pk=a.pk).update(cn_code="72142000")
        ActivityRecord.objects.filter(pk=b.pk).update(cn_code="72139110", quantity=70)
    run, _ = calculate(org, user)
    goods = run.results["processes"][1]["goods"]
    assert goods == [
        {"cn_code": "72139110", "output": "70"},
        {"cn_code": "72142000", "output": "76"},
    ]
    assert "checks" not in missing(org)


def test_the_form_asks_for_the_code_only_when_there_are_several(client, plant):
    org, user, melting, rolling, doc, _ = plant
    two_codes(org, rolling)
    sign_in(client, user, org)
    with tenant(org.id):
        ActivityRecord.objects.filter(process=rolling, item="output").delete()
    values = {"item": "output", "unit": "t", "month": "2026-02-01", "process": rolling.pk}

    def send(**kw):
        html = client.post(f"/documents/{doc.id}/entries/", values | kw, follow=True).content
        return html.decode()

    assert "makes several" in send(quantity="10")
    assert "doesn&#x27;t make" in send(quantity="10", cn_code="72071114")
    assert "Confirmed: 10 t" in send(quantity="10", cn_code="72142000")
    assert "Confirmed: 5 t" in send(quantity="5", cn_code="72139110")  # another good, same log
    assert "already has" in send(quantity="5", cn_code="72139110")
    with tenant(org.id):
        ActivityRecord.objects.filter(process=melting, item="output", month=FEB).delete()
    assert "Confirmed: 9 t" in send(quantity="9", process=melting.pk, cn_code="72142000")
    with tenant(org.id):
        e = ActivityRecord.objects.get(process=melting, item="output", month=FEB)
        assert (e.cn_code, e.made_code) == ("", "72071114")


# --- the report -------------------------------------------------------------


def test_the_report_says_what_the_calculation_says(ready):
    org, user, *_ = ready
    report, new = make(org, user)
    assert new and (report.version, report.draft) == (1, True)
    assert hashlib.sha256(report.file.open("rb").read()).hexdigest() == report.sha256
    text = text_of(report)
    for expected in (
        "DRAFT: covers January to February only",
        "U27100GJ2004PTC012345",
        "INBHU",
        "21.764468, 72.151930",
        "37.252 t CO2",  # 4.202608 + 33.049653728: what the plant itself gave off
        "2.33101",
        "2.67113",
        "Net calorific value 17.09 GJ/t",
        "Emission factor 96.69296 t CO2/TJ",
        "Carbon content 1.09 %",
        "0.342 TJ",  # 20 t x 17.09 GJ/t
        "Dri Ltd",
        ["160", "t"][0],
        "138",  # MWh: 2 x 60 + 2 x 9
        "None & none <b>",  # shown as typed, never as markup
        "Table 2.8",
    ):
        assert expected in text, expected


def test_scrap_is_followed_through_the_plants_own_steel(ready):
    """Melting: 130 t / 200 t = 0.65. Rolling: 160 t of its billets x 0.65 / 152 t made."""
    org, user, melting, rolling, *_ = ready
    found = reports.scrap_per_tonne(calculate(org, user)[0])
    assert found[str(melting.pk)] == Decimal("0.65")
    assert found[str(rolling.pk)] == Decimal(104) / 152


def test_makers_of_one_code_are_listed_with_their_own_values_and_the_average(ready):
    org, user, melting, _, doc, _ = ready
    other = add_good(org, maker="Better Ltd", plant="Raipur")
    add_figures(org, user, other, doc, "1.65")
    record(org, user, melting, doc, FEB, "sponge_iron", "50", good=other)
    run = calculate(org, user)[0]
    with tenant(org.id):
        (row,) = reports.contents(run, reports._details(org, run))["bought"]
    assert (row["cn_code"], row["tonnes"], row["counted_at"]) == ("72031000", 150, "3.63")
    values = {m["maker"]: (m["tonnes"], m["per_tonne"], m["value"]) for m in row["makers"]}
    assert values == {"Dri Ltd": (100, "4.62", "default"), "Better Ltd": (50, "1.65", "actual")}


# --- free allocation and the summary ----------------------------------------


def allocated(org, run):
    with tenant(org.id):
        return reports._details(org, run)["allocation"]


def test_free_allocation_of_the_whole_plant(ready):
    """The plant of test_allocation.py: 0.2569125 for the billets. Rolling makes the same code here,
    so 0.063375 of its own, and 160 t of billets over 152 t made."""
    org, user, melting, rolling, *_ = ready
    found = allocated(org, calculate(org, user)[0])
    assert found["bought"] == {"72031000": "0.387075"}
    goods = found["goods"]
    assert goods[f"{melting.pk}:72071114"]["total"] == "0.2569125"
    total = Decimal(goods[f"{rolling.pk}:72071114"]["total"])
    assert total == Decimal("0.063375") + 160 * Decimal("0.2569125") / 152


def test_a_makers_verified_free_allocation_is_used(ready):
    org, user, melting, _, doc, good = ready
    add_figures(org, user, good, doc, "1.65")
    run = calculate(org, user)[0]
    assert allocated(org, run)["bought"] == {"72031000": "0.387075"}  # not in its report
    change(org, SupplierFigures, free_allocation=Decimal("0.25"))
    assert "Something has changed" in missing(org)["emissions"][0]
    found = allocated(org, calculate(org, user)[0])
    assert Decimal(found["bought"]["72031000"]) == Decimal("0.25")
    billet = found["goods"][f"{melting.pk}:72071114"]
    assert Decimal(billet["precursors"]) == Decimal("0.125")


def test_the_summary_has_the_results_and_keeps_the_rest_private(ready):
    org, user, *_ = ready
    report, _ = make(org, user)
    assert hashlib.sha256(report.summary_file.open("rb").read()).hexdigest() == (
        report.summary_sha256
    )
    text = text_of(report, summary=True)
    for expected in (
        "summary emissions report",
        "DRAFT: covers January to February only",
        "U27100GJ2004PTC012345",
        "21.764468, 72.151930",
        "2.33101",
        "2.67113",
        "0.25691",
        "0.065 (E)",
        "97.5%",
        "37.252 t CO2",
        "Dri Ltd",
        "4.62",
    ):
        assert expected in text, expected
    text = re.sub(r"\b[0-9a-f]{16,}\b", "", text)  # a fingerprint can hold any digits
    for private in ("200", "152", "130 t", "MWh", "coal", "Scrap", "scrap", "0.65"):
        assert private not in text.replace("2004", "").replace("E) 0.065", ""), private
    full = text_of(report)
    assert "Free allocation" in full and "0.387" in full and "eu-2025-2620-v1" in full


def test_a_code_the_eu_does_not_list_stops_the_report(ready):
    org, user, _, rolling, *_ = ready
    with tenant(org.id):
        rolling.cn_codes = ["72142001"]
        rolling.save()
    calculate(org, user)
    assert "CN 7214 20 01 isn't in the EU's list" in missing(org)["cannot"][0]


def test_a_report_from_before_there_was_a_summary(client, ready):
    org, user, *_ = ready
    new, _ = make(org, user)
    with tenant(org.id):
        old = EmissionsReport.objects.create(
            organisation=org,
            run=new.run,
            year=2026,
            version=2,
            draft=True,
            details={k: v for k, v in new.details.items() if k != "allocation"},
            file=new.file.name,
            sha256=new.sha256,
            made_by=user,
        )
    with tenant(org.id):  # nor did its calculation keep the country codes
        results = deepcopy(new.run.results)
        for line in (line for p in results["processes"] for line in p["lines"] if line["good"]):
            del line["good"]["country_code"], line["good"]["free_allocation"]
        fields = {f.name: getattr(new.run, f.name) for f in new.run._meta.fields}
        for name in ("id", "results", "created_at", "made_at", "ran_at", "at"):
            fields.pop(name, None)
        run = type(new.run).objects.create(**fields, results=results)
        oldest = EmissionsReport.objects.create(
            organisation=org,
            run=run,
            year=2026,
            version=3,
            draft=True,
            details=old.details,
            file=new.file.name,
            sha256=new.sha256,
            made_by=user,
        )
    sign_in(client, user, org)
    html = client.get("/reports/").content.decode()
    assert f"/reports/{oldest.id}/file/" in html and "Something has changed" in html
    calculate(org, user)
    html = client.get("/reports/").content.decode()
    assert f"/reports/{old.id}/file/" in html and f"/reports/{old.id}/summary/" not in html
    assert client.get(f"/reports/{old.id}/summary/").status_code == 404
    again, made = make(org, user)
    assert made and again.version == 4 and again.summary_file


def test_a_fuel_sold_by_the_litre_shows_its_tonnes(ready):
    """1,210 L of diesel at 1.21 kL per tonne is 1 t, 0.043 TJ."""
    org, user, _, rolling, doc, _ = ready
    record(org, user, rolling, doc, FEB, "diesel", "1210", "L")
    run = calculate(org, user)[0]
    with tenant(org.id):
        streams = reports.contents(run, reports._details(org, run))["processes"][1]["streams"]
    diesel = next(s for s in streams if s["item"] == "diesel")
    assert (diesel["converted"], diesel["energy"]) == (1, Decimal("0.043"))
    product = Decimal(1)
    for _, value, unit in diesel["factors"]:
        product *= value / 1000 if unit == "GJ/t" else value
    assert product == Decimal(diesel["emissions"])


def test_a_whole_year_is_not_a_draft(plant, monkeypatch):
    org, user, melting, rolling, doc, _ = plant
    fill_in(org, melting, rolling)
    for n in range(3, 13):
        m = date(2026, n, 1)
        record(org, user, melting, doc, m, "scrap", "65")
        record(org, user, melting, None, m, "output", "60", note="Log book, page 4")
        record(org, user, rolling, doc, m, "billets", "50", made_in=melting)
        record(org, user, rolling, doc, m, "output", "45")
    set_today(monkeypatch, date(2027, 1, 9))
    calculate(org, user)
    report, _ = make(org, user)
    text = text_of(report)
    assert not report.draft and "DRAFT" not in text
    assert "1 January to 31 December 2026" in text
    assert "Log book, page 4" in text and "December 2026" in text


def test_making_it_again_gives_a_new_version_only_if_something_changed(ready):
    org, user, *_ = ready
    first, _ = make(org, user)
    assert make(org, user) == (first, False)
    change(org, YearDetails, gaps="March coal was estimated.")
    second, new = make(org, user)
    assert new and second.version == 2
    assert "March coal" in text_of(second) and "March coal" not in text_of(first)
    with tenant(org.id):
        assert AuditEvent.objects.filter(action="report.make").count() == 2


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE capture_emissionsreport SET draft = false",
        "DELETE FROM capture_emissionsreport",
        "TRUNCATE capture_emissionsreport CASCADE",
    ],
)
def test_reports_are_never_changed_or_deleted(ready, sql):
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


def test_tenants_cannot_see_or_write_each_others_reports(client, ready, two_orgs):
    org, user, *_ = ready
    _, other, _, stranger = two_orgs
    report, _ = make(org, user)
    with connection.cursor() as c:
        for table, rows in (
            ("capture_emissionsreport", 1),
            ("capture_yeardetails", 1),
            ("capture_gooddetails", 2),
        ):
            for who, count in ((org.id, rows), (other.id, 0), (None, 0)):  # no tenant: no rows
                with tenant(who):
                    c.execute(f"SELECT count(*) FROM {table}")
                    assert c.fetchone()[0] == count
    with (
        tenant(org.id),
        pytest.raises(ProgrammingError, match="row-level security"),
        transaction.atomic(),
    ):
        YearDetails.objects.create(organisation=other, year=2026)
    urls = [f"/reports/{report.id}/{name}/" for name in ("file", "summary")]
    sign_in(client, stranger, other)
    assert [client.get(url).status_code for url in urls] == [404, 404]
    assert b"Version 1" not in client.get("/reports/").content
    client.logout()
    assert [client.get(url).status_code for url in urls] == [302, 302]


# --- the pages --------------------------------------------------------------


def test_answer_the_questions_and_make_the_report(client, plant):
    org, user, melting, rolling, *_ = plant
    calculate(org, user)
    sign_in(client, user, org)
    html = client.get("/reports/").content.decode()
    assert "What the report still needs" in html and "/make/" not in html
    client.post(
        "/plant/edit/",
        {
            "name": "Unit 1",
            "address": "GIDC",
            "coordinates": "21.7644687, 72.1519301",
            "unlocode": "in bhu",
            "operator_registration": "U27100",
            "operator_address": "Station Road",
        },
    )
    answers = dict.fromkeys(reports.CANNOT, "False") | {"own_power": "none", "gaps": "None"}
    for process in (melting, rolling):
        for name in ("manganese", "chromium", "nickel", "other_alloys", "pre_consumer"):
            answers[f"{process.pk}-72071114-{name}"] = "0.5"
    html = client.post("/reports/2026/details/", answers, follow=True).content.decode()
    assert "Details for 2026 saved." in html and "still needs" not in html
    assert "this makes a draft up to February" in html
    with tenant(org.id):
        assert Installation.objects.get().facts()["coordinates"] == "21.764469, 72.151930"
        assert Installation.objects.get().unlocode == "INBHU"
        assert AuditEvent.objects.filter(action="report.details").count() == 1
    client.post("/reports/2026/details/", answers)  # the same again: nothing to log
    with tenant(org.id):
        assert AuditEvent.objects.filter(action="report.details").count() == 1
    html = client.post("/reports/2026/make/", follow=True).content.decode()
    assert "Emissions report 2026, version 1 made." in html
    with tenant(org.id):
        report = EmissionsReport.objects.get()
    response = client.get(f"/reports/{report.id}/file/")
    assert b"".join(response.streaming_content).startswith(b"%PDF-")
    assert "no-store" in response["Cache-Control"]
    assert "Emissions report 2026 v1, draft.pdf" in response["Content-Disposition"]


def test_wrong_answers_are_refused(client, ready):
    org, user, melting, *_ = ready
    sign_in(client, user, org)
    key = f"{melting.pk}-72071114-"
    html = client.post(
        "/reports/2026/details/",
        {f"{key}manganese": "70", f"{key}nickel": "40", "gaps": "कोई नहीं"},
    ).content.decode()
    assert "more than 100%" in html and "in English letters" in html
    with tenant(org.id):
        assert YearDetails.objects.get().gaps == "None & none <b>"


@pytest.mark.parametrize(
    "values, error",
    [
        ({"coordinates": "21.76, 72.15"}, "at least 6 decimals"),
        ({"coordinates": "72.151930, 21.764468"}, "latitude first"),
        ({"unlocode": "Bhavnagar"}, "three more characters"),
        ({"address": "भावनगर"}, "English letters"),
    ],
)
def test_plant_details_are_checked(values, error):
    form = InstallationForm({"name": "Unit 1", "address": "x"} | values)
    assert not form.is_valid() and error in str(form.errors)


@pytest.mark.parametrize("role", ["viewer", "verifier"])
def test_read_only_roles_can_open_reports_but_not_make_them(client, ready, role):
    org, user, *_ = ready
    report, _ = make(org, user)
    set_role(user, role)
    sign_in(client, user, org)
    html = client.get("/reports/").content
    assert b"Version 1" in html and b"/make/" not in html and b"Save details" not in html
    assert client.get(f"/reports/{report.id}/file/").status_code == 200
    assert client.get(f"/reports/{report.id}/summary/").status_code == 200
    assert client.post("/reports/2026/make/").status_code == 403
    assert client.post("/reports/2026/details/").status_code == 403


def test_the_page_says_when_the_report_is_out_of_date(client, ready):
    org, user, *_ = ready
    make(org, user)
    sign_in(client, user, org)
    assert b"no longer matches" not in client.get("/reports/").content
    change(org, Installation, unlocode="INIXY")
    assert b"no longer matches" in client.get("/reports/").content


def test_a_year_with_nothing_in_it_still_opens(client, two_orgs):
    org, _, user, _ = two_orgs
    sign_in(client, user, org)
    html = client.get("/reports/").content
    assert b"set up yet" in html and b"be calculated yet" in html
    add_process(org)
    add(org, user)
    assert client.get("/reports/").status_code == 200
    assert client.post("/reports/2026/make/").status_code == 302
    assert client.get("/reports/2025/").status_code == 404
