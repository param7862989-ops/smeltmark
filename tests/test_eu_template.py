"""The European Commission's own spreadsheet for the emissions report, filled in from a report."""

import hashlib
import io
import re
import zipfile
from decimal import Decimal
from xml.etree import ElementTree

import pytest
from samples import set_role, sign_in
from test_binder import filled, outputs
from test_emissions import FEB, JAN, add_figures, add_good, calculate, plant, record, today
from test_reports import change, fill_in, make

from capture import eu_template, monitoring, reports
from capture.forms import InstallationForm
from capture.models import (
    ActivityRecord,
    EmissionsReport,
    GoodDetails,
    Installation,
    MonitoringPlan,
    Process,
)
from core.models import AuditEvent
from core.tenancy import tenant

pytestmark = pytest.mark.django_db
__all__ = ["filled", "plant", "today"]  # fixtures

PARTS = {
    "street": "GIDC Road",
    "street_number": "Plot 4",
    "postcode": "364001",
    "city": "Bhavnagar",
    "operator_street": "Station Road",
    "operator_street_number": "12",
    "operator_postcode": "364002",
    "operator_city": "Bhavnagar",
    "operator_country": "IN",
    "operator_registry_id": "IN123",
}
GOODS, MATERIALS = eu_template.GOODS, eu_template.MATERIALS


@pytest.fixture
def ready(plant):
    """The usual plant, but Rolling makes rebar, so each CN code belongs to one process."""
    org, _, melting, rolling, *_ = plant
    fill_in(org, melting, rolling)
    with tenant(org.id):
        Process.objects.filter(pk=rolling.pk).update(cn_codes=["72142000"])
        GoodDetails.objects.filter(process=rolling).update(cn_code="72142000")
    return plant


def report_of(ready):
    org, user, *_ = ready
    calculate(org, user)
    return make(org, user)[0]


def cells(org, report):
    with tenant(org.id):
        return eu_template.cells(report)


def cannot(org, report):
    with tenant(org.id):
        return eu_template.cannot(report)


def streams(sheets):
    """The rows of sheet B as dicts, by column."""
    rows = {}
    for ref, value in sheets["B_EmInst"].items():
        col, row = re.fullmatch(r"([A-Z]+)(\d+)", ref).groups()
        rows.setdefault(int(row), {})[col] = value
    return [rows[n] for n in sorted(rows)]


def tonnes_of_co2(row):
    """What the template's own formulas in sheet B make of a row."""
    if row["D"] == "Combustion":
        return row["F"] * row["H"] / 1000 * row["J"] * row["N"] / 100
    if row["D"] == "Mass Balance":
        return row["F"] * row["L"] * Decimal("3.664")
    return row["F"] * row["J"] * row["P"] / 100


def opened(data):
    return zipfile.ZipFile(io.BytesIO(data))


def in_sheet(z, sheet, ref):
    text = z.read(eu_template._parts()[sheet]).decode()
    return re.search(rf'<c r="{ref}"[^>]*?(?:/>|>(.*?)</c>)', text)[1]


# --- the template itself ----------------------------------------------------


def test_the_template_is_the_commissions_file_untouched():
    digest = hashlib.sha256(eu_template.FILE.read_bytes()).hexdigest()
    assert digest == "744194f601befd2cb0f5c086e7301e0d3713d9e315808854bf828a228772fc44"


def test_only_input_cells_can_be_filled():
    with pytest.raises(ValueError, match="K19 is a formula"):
        eu_template.fill({"C_Emissions&Energy": {"K19": Decimal(1)}})
    with pytest.raises(ValueError, match="no cell ZZ9"):
        eu_template.fill({"A_InstData": {"ZZ9": "x"}})


def test_the_templates_lists_are_read():
    _, kind, name, letters = eu_template._codes()["72071114"]
    assert (kind, letters) == ("Crude steel", "(C)(D)(E)") and name.startswith("Semi-finished")
    assert eu_template._codes()["72031000"][3] == ""
    assert eu_template._countries()["IN"] == "India"


@pytest.mark.parametrize(
    "text, wanted",
    [
        ("Shree & Sons", "Shree & Sons"),
        ("Vāghela Iron", "Vaghela Iron"),
        ("60% scrap/iron_ore", "60 percent scrap-iron-ore"),
        ('=HYPERLINK("http:x")', 'HYPERLINK "http x"'),
        ("a\n\n  b", "a b"),
    ],
)
def test_only_the_characters_the_template_allows(text, wanted):
    assert eu_template.clean(text) == wanted


# --- what goes into it ------------------------------------------------------


def test_the_plant_by_hand(ready):
    """The figures are those in the `plant` fixture. They were also checked by having LibreOffice
    work out the template's own formulas for two made-up plants."""
    org, *_ = ready
    sheets, _ = cells(org, report_of(ready))
    a = sheets["A_InstData"]
    assert (a["I9"], a["I44"], a["I45"], a["I53"]) == (2026, "Unit 1", "India", "INBHU")
    assert (a["I56"], a["I57"]) == (Decimal("21.764468"), Decimal("72.151930"))
    assert a["I43"] == "DRAFT - the figures stop at February 2026"
    assert a["I88"] is False

    coal, *metals = streams(sheets)[::-1]
    assert sorted(row["F"] for row in metals) == [-200, 100, 130]
    assert {row["D"] for row in metals} == {"Mass Balance"}
    assert (coal["D"], coal["E"]) == ("Combustion", "Non-coking coal steam coal - Rolling")
    assert (coal["F"], coal["G"], coal["N"]) == (20, "t", 100)
    assert (coal["H"], sheets["C_Emissions&Energy"]["M25"]) == (
        Decimal("17.09"),
        Decimal("0.3418"),
    )

    goods = sheets[GOODS]
    assert goods["F90"] == "72071114" and goods["P90"] == 200
    assert goods["M34"] == Decimal("4.202608")
    assert (goods["F262"], goods["P262"], goods["M206"]) == (
        "72142000",
        152,
        Decimal("33.049653728"),
    )
    # 130 t of scrap for 200 t of steel, 30% of it pre-consumer
    assert (goods["AM90"], goods["AN90"], goods["AH90"]) == (Decimal("0.65"), 30, Decimal("0.65"))

    own, bought, use = sheets[MATERIALS]["D20"], sheets[MATERIALS], sheets["K_PrecursorAveraging"]
    assert own == "72071114-1-1(E): Semi-finished products, of iron or non-a"
    assert (bought["H232"], bought["V232"], bought["Z232"]) == ("72031000", 100, "Default")
    assert "AA232" not in bought  # the template looks up the default value itself
    # sorted by CN code: the sponge iron goes into process 1, the billets into process 2
    assert (use["M18"], use["N19"]) == (100, 160)


def test_the_streams_add_up_to_the_report(ready):
    org, user, melting, rolling, doc, _ = ready
    record(org, user, rolling, doc, FEB, "natural_gas", "12000", "SCM")
    record(org, user, rolling, doc, JAN, "natural_gas", "90", "MMBtu")
    record(org, user, rolling, doc, JAN, "diesel", "1210", "L")
    record(org, user, melting, doc, JAN, "limestone", "5")
    report = report_of(ready)
    sheets, _ = cells(org, report)
    own = sum(Decimal(p["own_emissions"]) for p in contents(org, report)["processes"])
    rows = streams(sheets)
    assert len(rows) == 8
    assert abs(sum(map(tonnes_of_co2, rows)) - own) < Decimal("1e-15")
    assert sheets[GOODS]["M34"] + sheets[GOODS]["M206"] == own


def contents(org, report):
    with tenant(org.id):
        return reports.contents(report.run, report.details)


def test_gas_is_converted_from_15_degrees_to_0(ready):
    org, user, _, rolling, doc, _ = ready
    record(org, user, rolling, doc, FEB, "natural_gas", "28815", "SCM")
    gas = next(
        s
        for s in streams(cells(org, report_of(ready))[0])
        if s["D"] == "Combustion" and s["E"].startswith("Natural gas")
    )
    assert (round(gas["F"], 9), gas["G"]) == (Decimal("27.315"), "1000Nm3")


def test_a_verified_maker_brings_its_own_figures(ready):
    org, user, _, _, doc, good = ready
    add_figures(org, user, good, doc, "1.92")
    j = cells(org, report_of(ready))[0][MATERIALS]
    assert (j["Z232"], j["AA232"]) == ("Actual", Decimal("1.92"))
    assert j["AC232"] > 0


def test_two_makers_of_one_code_are_averaged_over_the_plant(ready):
    org, user, melting, _, doc, _ = ready
    other = add_good(org, maker="Raipur Ispat")
    record(org, user, melting, doc, FEB, "sponge_iron", "10", good=other)
    sheets, _ = cells(org, report_of(ready))
    use = sheets["K_PrecursorAveraging"]
    assert (use["J18"], use["M18"]) == (True, 110)
    assert sorted((use["L228"], use["L229"])) == [10, 100]
    assert len([ref for ref in sheets["F_ConnectInst"] if ref.startswith("D")]) == 2
    assert {sheets[MATERIALS][ref][:6] for ref in ("O232", "O233")} == {"Inst1:", "Inst2:"}


def test_what_is_left_names_the_cells(ready):
    org, *_ = ready
    report = report_of(ready)
    spots = {spot: what for _, spot, what in cells(org, report)[1]}
    assert {"I30", "I31", "I33:I37", "I47:I51", "I62", "I67:I83", "F80", "F252"} <= set(spots)
    assert "doesn't name one" in spots["AG90"]
    assert "40 t wasn't used here" in spots["W20"]  # 200 t made, 160 t rolled


def test_given_addresses_and_the_reducing_agent_are_filled_in(ready):
    org, *_ = ready
    change(org, Installation, **PARTS)
    change(org, GoodDetails, reducing_agent="Coal")
    sheets, left = cells(org, report_of(ready))
    a = sheets["A_InstData"]
    assert (a["I30"], a["I31"]) == ("IN123", "India")
    assert [a[f"I{n}"] for n in (33, 34, 36, 37)] == ["Bhavnagar", "Station Road", "12", "364002"]
    assert [a[f"I{n}"] for n in (47, 48, 50, 51)] == ["Bhavnagar", "GIDC Road", "Plot 4", "364001"]
    assert sheets[GOODS]["AG90"] == "Coal or coke"
    assert not {"I30", "I31", "I33:I37", "I47:I51", "AG90"} & {spot for _, spot, _ in left}


def test_the_monitoring_plan_describes_the_processes(filled):
    org, user, *_ = filled
    outputs(org, user)
    with tenant(org.id):
        report = EmissionsReport.objects.get()
    sheets, left = cells(org, report)
    assert sheets["A_InstData"]["I62"] == "2026 version 1"
    assert sheets[GOODS]["F80"] == "Scrap goes in & steel comes out."
    assert not {"I62", "F80", "F252"} & {spot for _, spot, _ in left}


def test_the_share_of_default_values_differs_for_our_own_steel(ready):
    """The billets' 4.62-per-tonne sponge iron counts in the report but not in the EU file."""
    org, *_ = ready
    report = report_of(ready)
    with tenant(org.id):
        (found,) = eu_template.shares(report)
    assert (found["process"], found["eu_file"]) == ("Rolling", 0)
    assert round(Decimal(found["report"]), 4) == Decimal("0.9103")


# --- what doesn't fit -------------------------------------------------------


def test_one_code_in_two_processes_doesnt_fit(plant):
    org, _, melting, rolling, *_ = plant
    fill_in(org, melting, rolling)
    report = report_of(plant)
    assert any("made in Melting and Rolling" in why for why in cannot(org, report))
    with tenant(org.id), pytest.raises(eu_template.CantFill):
        eu_template.build(report)


def test_a_process_with_two_kinds_of_goods_doesnt_fit(ready):
    org, user, _, rolling, doc, _ = ready
    with tenant(org.id):
        Process.objects.filter(pk=rolling.pk).update(cn_codes=["72142000", "72181000"])
        ActivityRecord.objects.filter(process=rolling, item="output").update(cn_code="72142000")
        GoodDetails.objects.create(
            organisation=org, year=2026, process=rolling, cn_code="72181000", **ALLOYS
        )
    record(org, user, rolling, doc, FEB, "output", "0.5", cn_code="72181000")
    why = cannot(org, report_of(ready))
    assert any("goods of different kinds (Crude steel, Iron or steel products)" in w for w in why)


ALLOYS = dict.fromkeys(("manganese", "chromium", "nickel", "other_alloys", "pre_consumer"), 1)


def test_the_usual_plant_fits(ready):
    assert cannot(ready[0], report_of(ready)) == []


# --- the file ---------------------------------------------------------------


def test_everything_else_in_the_file_is_as_it_was(ready):
    org, *_ = ready
    report = report_of(ready)
    with tenant(org.id):
        data = eu_template.build(report)
    sheets, _ = cells(org, report)
    changed = {eu_template._parts()[name] for name in sheets}
    with zipfile.ZipFile(eu_template.FILE) as old, opened(data) as new:
        assert new.testzip() is None and new.namelist() == old.namelist()
        for name in old.namelist():
            before, after = old.read(name), new.read(name)
            if name == "xl/workbook.xml":
                assert after.replace(b' fullCalcOnLoad="1"', b"") == before
            elif name in changed:
                ElementTree.fromstring(after)
                assert before.count(b"<f") == after.count(b"<f")  # every formula is still there
                assert before.count(b"<c ") == after.count(b"<c ")
                assert b"<sheetProtection" in after
            else:
                assert after == before
        assert in_sheet(new, "A_InstData", "I9") == "<v>2026</v>"
        assert "Unit 1" in in_sheet(new, "A_InstData", "I44")
        assert in_sheet(new, GOODS, "P90") == "<v>200</v>"


def test_a_name_cant_become_a_formula_or_break_the_file(ready):
    org, *_ = ready
    change(org, Installation, name='=1+1 <b> & "x"')
    report = report_of(ready)
    with tenant(org.id), opened(eu_template.build(report)) as z:
        cell = in_sheet(z, "A_InstData", "I44")
    assert "<f" not in cell and "<b>" not in cell and "1-1 b &amp; " in cell


# --- the pages --------------------------------------------------------------


def test_read_the_page_and_download(client, ready):
    org, user, *_ = ready
    report = report_of(ready)
    sign_in(client, user, org)
    url = f"/reports/{report.id}/eu-file/"
    assert url in client.get("/reports/").content.decode()
    html = client.get(url).content.decode()
    assert "they will see it all" in html and "This report is a draft up to February 2026" in html
    assert "Don't use Excel in a browser" in html
    assert "I67:I83" in html and "One figure will differ" in html and "CC BY 4.0" in html
    client.cookies["django_language"] = "hi"
    assert "ब्राउज़र वाला Excel इस्तेमाल न करें" in client.get(url).content.decode()
    answer = client.get(url + "download/")
    data = b"".join(answer.streaming_content)
    assert "EU emissions report 2026 v1, draft.xlsx" in answer["Content-Disposition"]
    assert answer["Cache-Control"] == "private, no-store"
    with opened(data) as z:
        assert in_sheet(z, GOODS, "P90") == "<v>200</v>"
    with tenant(org.id):
        event = AuditEvent.objects.get(action="report.eu_file")
    assert event.details["sha256"] == hashlib.sha256(data).hexdigest()


def test_a_report_that_doesnt_fit_says_why_and_has_no_file(client, plant):
    org, user, melting, rolling, *_ = plant
    fill_in(org, melting, rolling)
    url = f"/reports/{report_of(plant).id}/eu-file/"
    sign_in(client, user, org)
    html = client.get(url).content.decode()
    assert "made in Melting and Rolling" in html and "download" not in html
    assert client.get(url + "download/").url == url


@pytest.mark.parametrize("role", ["viewer", "verifier"])
def test_read_only_roles_can_download_it(client, ready, role):
    org, user, *_ = ready
    url = f"/reports/{report_of(ready).id}/eu-file/"
    set_role(user, role)
    sign_in(client, user, org)
    html = client.get(url).content.decode()
    assert "plant/edit" not in html
    assert client.get(url + "download/").status_code == 200


def test_another_company_cant_reach_it(client, ready, two_orgs):
    _, other, _, stranger = two_orgs
    url = f"/reports/{report_of(ready).id}/eu-file/"
    urls = [url, url + "download/"]
    sign_in(client, stranger, other)
    assert [client.get(u).status_code for u in urls] == [404, 404]
    client.logout()
    assert [client.get(u).status_code for u in urls] == [302, 302]


# --- the plant's extra details ----------------------------------------------


PLANT = {"name": "Unit 1", "address": "GIDC"}


def test_the_parts_are_asked_only_once_the_plant_is_there(client, ready):
    org, user, *_ = ready
    assert "street" not in InstallationForm().fields
    sign_in(client, user, org)
    assert "For the EU&#x27;s Excel file" in client.get("/plant/edit/").content.decode().replace(
        "EU's", "EU&#x27;s"
    )
    assert client.post("/plant/edit/", PLANT | PARTS).status_code == 302
    assert "GIDC Road" in client.get("/plant/").content.decode()
    with tenant(org.id):
        assert Installation.objects.get().eu_file() == PARTS
        assert (
            AuditEvent.objects.filter(action="plant.edit").latest("id").details["after"]["street"]
            == "GIDC Road"
        )


@pytest.mark.parametrize(
    "values, field",
    [
        ({"operator_registry_id": "DE1"}, "operator_registry_id"),
        ({"city": "भावनगर"}, "city"),
        ({"street": "x" * 71}, "street"),
    ],
)
def test_wrong_parts_are_refused(ready, values, field):
    with tenant(ready[0].id):
        form = InstallationForm(PLANT | PARTS | values, instance=Installation.objects.get())
        assert list(form.errors) == [field]


def test_the_parts_ask_for_a_new_report_but_not_a_new_plan(filled):
    """An old report holds none of them, so leaving them empty leaves it current."""
    org, user, *_ = filled
    outputs(org, user)
    with tenant(org.id):
        report, plan = EmissionsReport.objects.get(), MonitoringPlan.objects.get()
        assert "eu_file" not in report.details and reports.is_current(report, org)
        Installation.objects.update(**PARTS)
        assert not reports.is_current(report, org)
        assert monitoring.is_current(plan, org)
