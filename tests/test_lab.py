"""Carbon contents from a laboratory, in place of the EU's standard values."""

from datetime import date
from decimal import Decimal

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.utils import ProgrammingError
from samples import PDF, add, add_process, set_role, sign_in
from test_emissions import (
    FEB,
    JAN,
    calculate,
    line,
    plant,
    record,
    refusals,
    results,
    set_today,
    today,
)
from test_reports import make, ready, text_of

from capture import checks, emissions, reports
from capture.models import CarbonReading, SourceDocument
from cbam_engine import measured_carbon, q
from core.models import AuditEvent
from core.tenancy import tenant

pytestmark = pytest.mark.django_db
__all__ = ["plant", "ready", "today"]  # fixtures

LAB = SourceDocument.Kind.LAB_REPORT


def lab_report(org, user, extra=b"lab"):
    return add(org, user, "lab.pdf", PDF + extra, kind=LAB)


def add_reading(org, user, process, doc, carbon, first=JAN, last=JAN, item="output", **kw):
    values = {
        "sample": f"H-{carbon}",
        "lab": "Bhavnagar Test House",
        "lab_type": "accredited",
        "accreditation": "TC-1234",
        "method": "ISO 15350",
    } | kw
    with tenant(org.id), transaction.atomic():
        return CarbonReading.objects.create(
            organisation=org,
            process=process,
            document=doc,
            item=item,
            carbon=Decimal(carbon),
            first=first,
            last=last,
            confirmed_by=user,
            **values,
        )


def form(process, **kw):
    return {
        "material": f"{process.id}:output",
        "sample": "H-101",
        "carbon": "0.22",
        "first": "2026-01-01",
        "last": "2026-02-01",
        "lab": "Bhavnagar Test House",
        "lab_type": "accredited",
        "accreditation": "TC-1234",
        "reason": "",
        "method": "ISO 15350",
        "complete": "on",
    } | kw


def readings(org):
    with tenant(org.id):
        return list(CarbonReading.objects.all())


def findings(org):
    with tenant(org.id):
        return {f.title: f for f in checks.run(2026) if f.kind == "lab_report"}


# --- the numbers ------------------------------------------------------------


def test_analyses_are_averaged():
    carbon = measured_carbon("c", q("10", "t"), [Decimal("0.22"), Decimal("0.26")], leaves=True)
    assert (carbon.content, carbon.leaves) == (Decimal("0.0024"), True)
    with pytest.raises(ValueError, match="no analysis"):
        measured_carbon("c", q("10", "t"), [])


def test_readings_count_only_for_their_months(plant):
    """January's steel at (0.22% + 0.26%) / 2, February's still at the standard 1.09%:
    in 1.417 + 1.91 = 3.327 t of carbon; out 100 x 0.0024 + 100 x 0.0109 = 1.33 t
    1.997 x 3.664 = 7.317008 t CO2; (462 + 7.317008) / 200 = 2.34658504"""
    org, user, melting, _, _, _ = plant
    doc = lab_report(org, user)
    for carbon in ("0.22", "0.26"):
        add_reading(org, user, melting, doc, carbon)
    process = results(calculate(org, user)[0])["Melting"]
    assert Decimal(process["per_tonne"]) == Decimal("2.34658504")
    standard, lab = sorted(
        (x for x in process["lines"] if x["leaves"]), key=lambda x: "readings" in x
    )
    assert Decimal(standard["emissions"]) == Decimal("-1.09") * Decimal("3.664")
    assert Decimal(lab["emissions"]) == Decimal("-0.24") * Decimal("3.664")
    assert "laboratory" in lab["basis"] and "B.5.4" in lab["references"][0]
    assert [r["carbon"] for r in lab["readings"]] == ["0.22", "0.26"]
    assert {r["document"] for r in lab["readings"]} == {str(doc.id)}
    assert "Table 5" in standard["references"][0]


def test_readings_of_scrap_count_too(plant):
    """Scrap 130 t at 0.3% and steel 200 t at 0.2%: 0.39 + 1.91 - 0.4 = 1.9 t of carbon."""
    org, user, melting, _, _, _ = plant
    doc = lab_report(org, user)
    add_reading(org, user, melting, doc, "0.3", last=FEB, item="scrap")
    add_reading(org, user, melting, doc, "0.2", last=FEB)
    process = results(calculate(org, user)[0])["Melting"]
    assert Decimal(process["own_emissions"]) == Decimal("1.9") * Decimal("3.664")
    assert line(process, "Carbon in steel scrap")["readings"][0]["sample"] == "H-0.3"


def test_a_kiln_counts_the_iron_it_makes(plant):
    org, user, *_, doc, _ = plant
    kiln = add_process(org, "Kiln", "sponge_iron")
    with tenant(org.id):
        kiln.cn_codes = ["72031000"]
        kiln.save()
    for m in (JAN, FEB):
        record(org, user, kiln, doc, m, "output", "50")
        record(org, user, kiln, doc, m, "non_coking_coal", "40")
    add_reading(org, user, kiln, lab_report(org, user), "0.5", last=FEB)
    (made,) = (x for x in results(calculate(org, user)[0])["Kiln"]["lines"] if x["leaves"])
    assert Decimal(made["emissions"]) == Decimal("-0.5") * Decimal("3.664")


def test_rolling_has_no_carbon_balance(plant):
    org, user, _, rolling, *_ = plant
    before = calculate(org, user)[0]
    add_reading(org, user, rolling, lab_report(org, user), "0.2", last=FEB)
    assert calculate(org, user) == (before, False)
    assert findings(org) == {}


def test_a_new_or_corrected_reading_asks_for_a_new_calculation(plant):
    org, user, melting, *_ = plant
    first = calculate(org, user)[0]
    reading = add_reading(org, user, melting, lab_report(org, user), "0.22", last=FEB)
    second, new = calculate(org, user)
    assert new and second.input_hash != first.input_hash
    assert calculate(org, user) == (second, False)
    with tenant(org.id):
        reading.lab = "Another Lab"  # the report prints it
        reading.save()
    third, new = calculate(org, user)
    assert new and third.input_hash == second.input_hash


# --- what the checks say ----------------------------------------------------


def test_material_measured_without_the_steel_stops_the_calculation(plant):
    org, user, melting, *_ = plant
    doc = lab_report(org, user)
    add_reading(org, user, melting, doc, "0.2", last=FEB, item="scrap")
    title = "Carbon measured in what goes into Melting, but not in what it makes"
    assert findings(org)[title].months == [JAN, FEB]
    assert refusals(org, user) == [title]
    add_reading(org, user, melting, doc, "0.2", last=JAN)
    assert findings(org)[title].months == [FEB]
    add_reading(org, user, melting, doc, "0.21", first=FEB, last=FEB)
    assert title not in findings(org)
    calculate(org, user)


def test_steel_measured_without_the_material_is_allowed(plant):
    """Steel usually holds less than the standard value, so this makes the figure higher."""
    org, user, melting, *_ = plant
    add_reading(org, user, melting, lab_report(org, user), "0.2", last=FEB)
    assert findings(org) == {}  # one reading is enough for two months: 4 x 2 / 12


def test_months_without_a_reading_and_too_few_readings(plant, monkeypatch):
    org, user, melting, *_ = plant
    doc = lab_report(org, user)
    add_reading(org, user, melting, doc, "0.2")
    (gap,) = findings(org).values()
    assert (gap.months, gap.must_fix) == ([FEB], False)
    set_today(monkeypatch, date(2026, 5, 2))  # four months over: two analyses
    few = findings(org)["Few laboratory readings of steel made in Melting"]
    assert (few.documents, few.must_fix) == ([doc], False) and "there is 1" in few.why


def test_readings_from_a_replaced_report(plant):
    org, user, melting, *_ = plant
    old = lab_report(org, user)
    add_reading(org, user, melting, old, "0.2", last=FEB)
    new = add(org, user, "lab2.pdf", PDF + b"lab2", kind=LAB, replaces=old)
    (f,) = findings(org).values()
    assert f.must_fix and f.documents == [new]


def test_a_lab_report_nobody_used(plant):
    org, user, melting, *_ = plant
    doc = lab_report(org, user)

    def unused():
        with tenant(org.id):
            return [d for f in checks.run(2026) for d in f.documents]

    assert unused() == [doc]
    add_reading(org, user, melting, doc, "0.2", last=FEB)
    assert unused() == []


# --- entering them ----------------------------------------------------------


def test_add_edit_and_remove_a_reading(client, plant):
    org, user, melting, *_ = plant
    doc = lab_report(org, user)
    sign_in(client, user, org)
    page = client.get(f"/documents/{doc.id}/").content.decode()
    assert "Steel made (Melting)" in page and "(Rolling)" not in page
    r = client.post(f"/documents/{doc.id}/carbon/", form(melting), follow=True)
    html = r.content.decode()
    assert "0.22% carbon" in html and "January 2026 to February 2026" in html
    (row,) = readings(org)
    assert (row.item, row.process_id, row.document_id, row.confirmed_by_id) == (
        "output",
        melting.id,
        doc.id,
        user.id,
    )
    assert "1 number recorded" in client.get("/documents/").content.decode()
    url = f"/documents/carbon/{row.id}/"
    assert f'value="{melting.id}:output" selected' in client.get(url).content.decode()
    client.post(url, form(melting, carbon="0.25"))
    assert readings(org)[0].carbon == Decimal("0.25")
    client.post(f"{url}remove/")
    assert readings(org) == []
    with tenant(org.id):
        events = AuditEvent.objects.filter(action__startswith="carbon.").order_by("id")
        assert [e.action for e in events] == ["carbon.add", "carbon.edit", "carbon.remove"]
        assert events[1].details["before"]["carbon"] == "0.22"


@pytest.mark.parametrize(
    "wrong, says",
    [
        ({"complete": ""}, "required"),
        ({"accreditation": ""}, "Enter it"),
        ({"lab_type": "independent"}, "only with a reason"),
        ({"lab_type": "own"}, "Select a valid choice"),
        ({"carbon": "22"}, "more than 7% carbon"),
        ({"first": "2026-02-01", "last": "2026-01-01"}, "before the first month"),
        ({"last": "2026-12-01"}, "Select a valid choice"),
        ({"lab": "प्रयोगशाला"}, "English"),
        ({"material": "x:output"}, "Select a valid choice"),
    ],
)
def test_wrong_readings_are_refused(client, plant, wrong, says):
    org, user, melting, *_ = plant
    doc = lab_report(org, user)
    sign_in(client, user, org)
    r = client.post(f"/documents/{doc.id}/carbon/", form(melting, **wrong))
    assert says in r.content.decode() and readings(org) == []


def test_only_what_matters_for_the_kind_of_laboratory_is_kept(client, plant):
    org, user, melting, *_ = plant
    doc = lab_report(org, user)
    sign_in(client, user, org)
    url = f"/documents/{doc.id}/carbon/"
    client.post(url, form(melting, reason="Left over"))
    client.post(url, form(melting, sample="2", lab_type="independent", reason="Too far"))
    assert {(r.accreditation, r.reason) for r in readings(org)} == {
        ("TC-1234", ""),
        ("", "Too far"),
    }


def test_one_sample_counts_once(client, plant):
    org, user, melting, *_ = plant
    doc = lab_report(org, user)
    add_reading(org, user, melting, doc, "0.2", sample="h-101")
    with pytest.raises(IntegrityError):
        add_reading(org, user, melting, doc, "0.3", sample="h-101")
    new = add(org, user, "lab2.pdf", PDF + b"lab2", kind=LAB, replaces=doc)
    sign_in(client, user, org)
    r = client.post(f"/documents/{new.id}/carbon/", form(melting))
    assert b"already has that sample" in r.content and len(readings(org)) == 1
    client.post(f"/documents/{doc.id}/carbon/", form(melting, sample="H-102"))  # the old version
    assert len(readings(org)) == 1


def test_a_process_with_readings_stays(client, two_orgs):
    org, _, user, _ = two_orgs
    melting = add_process(org)
    add_reading(org, user, melting, lab_report(org, user), "0.2")
    sign_in(client, user, org)
    r = client.post(f"/plant/processes/{melting.id}/remove/", follow=True)
    assert "can&#x27;t be removed" in r.content.decode()


def test_only_editors_can_change_readings(client, plant):
    org, user, melting, *_ = plant
    doc = lab_report(org, user)
    row = add_reading(org, user, melting, doc, "0.2")
    set_role(user, "verifier")
    sign_in(client, user, org)
    html = client.get(f"/documents/{doc.id}/").content.decode()
    assert "0.2% carbon" in html and "Add a reading" not in html
    for path in (
        f"/documents/{doc.id}/carbon/",
        f"/documents/carbon/{row.id}/",
        f"/documents/carbon/{row.id}/remove/",
    ):
        assert client.post(path, form(melting)).status_code == 403
    assert len(readings(org)) == 1


# --- tenant isolation -------------------------------------------------------


def test_tenants_cannot_reach_each_others_readings(client, two_orgs):
    a, b, ua, ub = two_orgs
    pa, pb = add_process(a), add_process(b)
    doc_a, doc_b = lab_report(a, ua), lab_report(b, ub)
    row = add_reading(a, ua, pa, doc_a, "0.2")
    add_reading(b, ub, pb, doc_b, "0.3")
    with connection.cursor() as c:
        for org in (a, b):
            with tenant(org.id):
                c.execute("SELECT organisation_id FROM capture_carbonreading")
                assert c.fetchall() == [(org.id,)]
        c.execute("SELECT count(*) FROM capture_carbonreading")  # no tenant set: fail closed
        assert c.fetchone()[0] == 0
    with (
        tenant(a.id),
        pytest.raises(ProgrammingError, match="row-level security"),
        transaction.atomic(),
    ):
        CarbonReading.objects.create(
            organisation=b,
            process=pa,
            document=doc_a,
            item="output",
            sample="x",
            carbon=1,
            first=JAN,
            last=JAN,
            lab="x",
            lab_type="accredited",
            accreditation="x",
            method="x",
            confirmed_by=ua,
        )
    sign_in(client, ub, b)
    for path in (
        f"/documents/{doc_a.id}/carbon/",
        f"/documents/carbon/{row.id}/",
        f"/documents/carbon/{row.id}/remove/",
    ):
        assert client.post(path, form(pa)).status_code == 404
    r = client.post(f"/documents/{doc_b.id}/carbon/", form(pa))
    assert b"Select a valid choice" in r.content and len(readings(b)) == 1


# --- the report -------------------------------------------------------------


def test_the_report_names_the_laboratory_and_the_summary_does_not(client, ready):
    org, user, melting, *_ = ready
    plain, _ = make(org, user)
    assert "laboratory analyses" not in text_of(plain)
    doc = lab_report(org, user)
    add_reading(org, user, melting, doc, "0.22")
    far = {"lab_type": "independent", "accreditation": "", "reason": "None within 400 km"}
    add_reading(org, user, melting, doc, "0.26", **far)
    with tenant(org.id):
        assert not reports.is_current(plain, org) or reports.missing(2026)
    calculate(org, user)
    report, new = make(org, user)
    text = text_of(report)
    assert new
    for expected in (
        "Melting: laboratory analyses of carbon",
        "Sample H-0.22",
        "Accredited to ISO/IEC 17025, TC-1234",
        "Not accredited, independent of the operator. None within 400 km",
        "Carbon content 0.24 %",
        "Carbon content 1.09 %",
    ):
        assert expected in text, expected
    assert "Test House" not in text_of(report, summary=True)
    sign_in(client, user, org)
    page = client.get("/emissions/").content.decode()
    assert "2 lab readings behind this" in page and "add its report" in page


def test_results_without_readings_look_as_they_did_before(plant):
    """So a calculation from before there were any still matches."""
    org, user, *_ = plant
    run = calculate(org, user)[0]
    assert not any("readings" in x for p in run.results["processes"] for x in p["lines"])
    with tenant(org.id):
        assert emissions.same(run, *emissions.prepare(2026))
