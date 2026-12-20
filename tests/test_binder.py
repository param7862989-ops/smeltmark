"""The evidence binder: everything a verifier starts from, in one ZIP."""

import hashlib
import io
import json
import zipfile
from decimal import Decimal

import pytest
from django.core.files.storage import default_storage
from django.db import DatabaseError, connection, transaction
from django.db.utils import ProgrammingError
from samples import JPEG, PDF, PDF_2_PAGES, PNG, add, set_role, sign_in
from test_emissions import FEB, add_figures, add_good, calculate, plant, record, today
from test_lab import add_reading
from test_monitoring import describe
from test_monitoring import fill_in as fill_in_plan
from test_reports import text_of

from capture import binder, checks, monitoring, reports
from capture.models import (
    ActivityRecord,
    EvidenceBinder,
    GoodDetails,
    Installation,
    Meter,
    SourceDocument,
    YearDetails,
)
from core.models import AuditEvent
from core.tenancy import tenant

pytestmark = pytest.mark.django_db
__all__ = ["plant", "today"]  # fixtures

Kind = SourceDocument.Kind


def outputs(org, user):
    """Calculate, then make the report and the plan."""
    calculate(org, user)
    with tenant(org.id):
        reports.make(org, user, 2026)
        monitoring.make(org, user, 2026, "Something changed, for a reason.")


@pytest.fixture
def filled(plant):
    """Everything filled in, and nothing made yet."""
    org, _, melting, rolling, *_ = plant
    fill_in_plan(org, melting, rolling)
    with tenant(org.id):
        Installation.objects.update(
            address="Plot 4, GIDC, Bhavnagar 364001, Gujarat, India",
            unlocode="INBHU",
            latitude=Decimal("21.764468"),
            longitude=Decimal("72.151930"),
            operator_registration="U27100GJ2004PTC012345",
            operator_address="12 Station Road, Bhavnagar",
        )
        YearDetails.objects.update(gaps="None")
        for process, code in ((melting, "72071114"), (rolling, "72142000")):
            GoodDetails.objects.create(
                organisation=org,
                year=2026,
                process=process,
                cn_code=code,
                manganese=Decimal("0.65"),
                chromium=Decimal("0.1"),
                nickel=Decimal(0),
                other_alloys=Decimal("0.2"),
                carbon=Decimal("0.2"),
                pre_consumer=Decimal(30),
            )
    return plant


@pytest.fixture
def ready(filled):
    org, user, *_ = filled
    outputs(org, user)
    return filled


def missing(org):
    with tenant(org.id):
        return binder.missing(org, 2026)


def make(org, user):
    with tenant(org.id):
        return binder.make(org, user, 2026)


def unpack(org, made):
    out = io.BytesIO()
    with tenant(org.id):
        binder.pack(made, out)
    archive = zipfile.ZipFile(out)
    assert archive.testzip() is None
    return {name: archive.read(name) for name in archive.namelist()}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def documents(made):
    return {d["name"]: d for d in made.details["documents"]}


# --- what it needs ----------------------------------------------------------


def test_it_needs_a_report_and_a_plan_that_match_what_is_recorded(filled):
    org, user, *_ = filled
    assert missing(org) == {
        "report": "Make the emissions report first.",
        "plan": "There is no monitoring plan for 2026 yet.",
    }
    with pytest.raises(binder.NotReady):
        make(org, user)
    outputs(org, user)
    assert missing(org) == {}
    with tenant(org.id):
        Meter.objects.update(location="Moved to the back gate")
    assert list(missing(org)) == ["plan"] and "no longer matches" in missing(org)["plan"]
    with tenant(org.id):
        ActivityRecord.objects.filter(item="non_coking_coal", month=FEB).update(quantity=11000)
    assert "no longer matches" in missing(org)["report"]
    with pytest.raises(binder.NotReady):
        make(org, user)


# --- what is in it ----------------------------------------------------------


def test_the_files_are_exactly_the_ones_that_were_made_and_added(ready):
    org, user, *_ = ready
    made, new = make(org, user)
    assert new and made.version == 1 and made.draft
    files = unpack(org, made)
    assert list(files) == [
        "1 Evidence index.pdf",
        "2 Emissions report.pdf",
        "3 Summary emissions report.pdf",
        "4 Monitoring plan.pdf",
        "documents/001 march.pdf",
        "5 Numbers used.json",
    ]
    assert files["documents/001 march.pdf"] == PDF
    prints = [made.sha256, made.report.sha256, made.report.summary_sha256, made.plan.sha256]
    assert [sha(data) for data in files.values()][:4] == prints
    # The numbers used can be checked against the fingerprint printed in the report.
    numbers = files["5 Numbers used.json"]
    assert sha(numbers) == made.report.run.input_hash
    assert json.loads(numbers) == made.report.run.inputs


def test_every_number_in_the_report_is_traced_to_its_source(ready):
    org, user, _, rolling, *_ = ready
    log = add(org, user, "log.pdf", PDF_2_PAGES, Kind.PRODUCTION_LOG)
    record(org, user, rolling, log, FEB, "lpg", "1.5")
    record(org, user, rolling, None, FEB, "diesel", "1210", "L", note="Pump book, page 4")
    for item in ("lpg", "diesel"):
        describe(org, rolling, item, why="none_here", source="invoice", stock="Counted.")
    outputs(org, user)
    made, _ = make(org, user)
    with tenant(org.id):
        recorded = {str(pk) for pk in ActivityRecord.objects.values_list("pk", flat=True)}
        run = made.report.run
        told = reports.contents(run, made.report.details)
        by_id = {d["id"]: d for d in made.details["documents"]}
        traced = [binder._trace(p, made.details, by_id) for p in told["processes"]]
    rows = [e for p in traced for g in p["groups"] for e in g["entries"]]
    assert sorted(e["id"] for e in rows) == sorted(recorded)  # each one, and once
    assert set(made.details["entries"]) == recorded
    for e in rows:
        assert e["by"] == user.email and (e["document"] or e["note"])
    # The totals are the report's own.
    for p, result in zip(traced, run.results["processes"], strict=True):
        totals = {Decimal(g["total"]) for g in p["groups"]}
        assert {Decimal(line["amount"]) for line in result["lines"]} | {
            Decimal(result["output"]),
            Decimal(result["electricity"]),
        } == totals
    text = text_of(made)
    for expected in (
        "DRAFT: covers January to February only",
        "18 numbers",
        "2 documents",
        "1 of the numbers has no document.",
        "Pump book, page 4",
        "Sponge iron, Dri Ltd: 100 t",
        "Non-coking coal (steam coal): 20,000 kg",
        "Electricity: 120 MWh",
        "002 log.pdf",
        user.email,
        run.input_hash[:20],
    ):
        assert expected in text, expected


def test_the_index_answers_each_point_of_what_a_verifier_receives(ready):
    """(EU) 2025/2551, Annex II, point 2.3, points (a) to (n)."""
    org, user, *_ = ready
    made, _ = make(org, user)
    with tenant(org.id):
        page = binder.html(made)
    for letter in "abcdefghijklmn":
        assert f"({letter})" in page
    text = text_of(made)
    assert "None was added. The plan describes" in text
    assert "2026 is the first period that is verified" in text
    assert "No supplier’s actual values were used" in text
    assert "No precursor under one CN code came from several" in text
    assert "No laboratory analysis was used" in text


def test_suppliers_figures_laboratory_reports_and_other_evidence_are_in_it(ready):
    org, user, melting, _, doc, _ = ready
    report = add(org, user, "verified.pdf", PDF_2_PAGES, Kind.VERIFICATION_REPORT)
    lab = add(org, user, "lab.png", PNG, Kind.LAB_REPORT)
    add(org, user, "stamp.jpg", JPEG, Kind.EVIDENCE)
    better = add_good(org, maker="Better Ltd", plant="Raipur")
    add_figures(org, user, better, report, "1.65")
    record(org, user, melting, doc, FEB, "sponge_iron", "50", good=better)
    add_reading(org, user, melting, lab, "0.2")
    with tenant(org.id):
        monitoring.StreamMethod.objects.filter(process=melting, item="output").update(
            sampling="One sample a month."
        )
        assert not [f for f in checks.run(2026) if "nothing taken" in f.title]
    outputs(org, user)
    made, _ = make(org, user)
    found = documents(made)
    assert set(found) == {"march.pdf", "verified.pdf", "lab.png", "stamp.jpg"}
    assert found["stamp.jpg"]["evidence"] and found["stamp.jpg"]["numbers"] == 0
    assert found["verified.pdf"]["numbers"] == found["lab.png"]["numbers"] == 1
    files = unpack(org, made)
    assert files[found["lab.png"]["file"]] == PNG and files[found["stamp.jpg"]["file"]] == JPEG
    text = text_of(made)
    for expected in (
        "Better Ltd, Raipur",
        "TUV",
        "3.63 t CO2 per t from 2 installations",  # (100 x 4.62 + 50 x 1.65) / 150
        f"Other evidence: document {found['stamp.jpg']['number']:03}",
        "Carbon, from laboratory reports",
    ):
        assert expected in text, expected


def test_a_month_recorded_as_zero_is_shown(ready):
    org, user, _, rolling, *_ = ready
    record(org, user, rolling, None, FEB, "lpg", "0", note="Burner not used")
    made, _ = make(org, user)
    assert [z["note"] for z in made.details["zeros"]] == ["Burner not used"]
    assert "Recorded as zero" in text_of(made)


def test_a_later_year_asks_for_last_years_verification(ready):
    org, user, *_ = ready
    made, _ = make(org, user)
    made.year = 2027
    with tenant(org.id):
        assert "Not in this binder. Ask the operator." in binder.html(made)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("../../etc/passwd.pdf", "001 _.._etc_passwd.pdf"),
        ("C:\\bills\\may.exe", "001 C__bills_may.pdf"),
        ("बिजली बिल.pdf", "001 बिजली बिल.pdf"),
        ("bill\u202efdp.exe", "001 billfdp.pdf"),
        (" . .pdf", "001 document.pdf"),
        ("x" * 250 + ".pdf", f"001 {'x' * 80}.pdf"),
    ],
)
def test_file_names_are_safe(name, expected):
    doc = SourceDocument(original_name=name, content_type="application/pdf")
    assert binder._file_name(1, doc) == expected


# --- versions ---------------------------------------------------------------


def test_documents_keep_their_numbers(ready):
    org, user, _, rolling, *_ = ready
    stamp = add(org, user, "stamp.jpg", JPEG, Kind.EVIDENCE)
    first, _ = make(org, user)
    assert make(org, user) == (first, False)
    assert {n: d["number"] for n, d in documents(first).items()} == {"march.pdf": 1, "stamp.jpg": 2}
    # A new bill sorts before the certificate, but the certificate stays 002.
    bill = add(org, user, "coal.pdf", PDF_2_PAGES, Kind.FUEL_INVOICE)
    record(org, user, rolling, bill, FEB, "lpg", "1")
    describe(org, rolling, "lpg", why="none_here", source="invoice", stock="Counted.")
    outputs(org, user)
    second, new = make(org, user)
    assert new and second.version == 2
    assert {n: d["number"] for n, d in documents(second).items()} == {
        "march.pdf": 1,
        "stamp.jpg": 2,
        "coal.pdf": 3,
    }
    # A replaced certificate gives up its number, and nothing else gets it.
    add(org, user, "stamp2.png", PNG, Kind.EVIDENCE, replaces=stamp)
    third, _ = make(org, user)
    assert {n: d["number"] for n, d in documents(third).items()} == {
        "march.pdf": 1,
        "coal.pdf": 3,
        "stamp2.png": 4,
    }
    assert "documents/002 stamp.jpg" in unpack(org, first)  # the old binder is as it was
    with tenant(org.id):
        assert AuditEvent.objects.filter(action="binder.make").count() == 3


def test_confirming_a_number_again_needs_a_new_binder(ready):
    org, user, *_ = ready
    first, _ = make(org, user)
    with tenant(org.id):
        ActivityRecord.objects.filter(item="scrap", month=FEB).first().save()
        assert not binder.is_current(first, first.report, first.plan)
    assert make(org, user)[1]


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE capture_evidencebinder SET version = 9",
        "DELETE FROM capture_evidencebinder",
        "TRUNCATE capture_evidencebinder CASCADE",
    ],
)
def test_binders_are_never_changed_or_deleted(ready, sql):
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


# --- handing it over --------------------------------------------------------


def test_a_damaged_or_missing_file_stops_the_download(client, ready):
    org, user, *_, doc, _ = ready
    made, _ = make(org, user)
    sign_in(client, user, org)
    path = default_storage.path(doc.file.name)
    with open(path, "ab") as f:
        f.write(b"x")
    response = client.get(f"/reports/binders/{made.id}/zip/", follow=True)
    assert b"001 march.pdf isn&#x27;t the file that was added" in response.content
    default_storage.delete(doc.file.name)
    response = client.get(f"/reports/binders/{made.id}/zip/", follow=True)
    assert b"001 march.pdf is missing" in response.content


def test_the_page_makes_and_lists_binders(client, ready):
    org, user, *_ = ready
    sign_in(client, user, org)
    assert "Make a draft binder" in client.get("/reports/2026/").content.decode()
    page = client.post("/reports/2026/binder/", follow=True).content.decode()
    assert "Evidence binder 2026, version 1 made." in page and "1 document<" in page
    assert "Nothing has changed since binder version 1" in (
        client.post("/reports/2026/binder/", follow=True).content.decode()
    )
    with tenant(org.id):
        made = EvidenceBinder.objects.get()
    response = client.get(f"/reports/binders/{made.id}/zip/")
    assert response["Content-Type"] == "application/zip"
    assert "no-store" in response["Cache-Control"]
    assert "Evidence binder 2026 v1, draft.zip" in response["Content-Disposition"]
    data = b"".join(response.streaming_content)
    assert int(response["Content-Length"]) == len(data)
    assert "documents/001 march.pdf" in zipfile.ZipFile(io.BytesIO(data)).namelist()
    index = client.get(f"/reports/binders/{made.id}/")
    assert b"".join(index.streaming_content).startswith(b"%PDF-")
    with tenant(org.id):
        Meter.objects.update(location="Moved")
    page = client.get("/reports/2026/").content.decode()
    assert "Binder version 1 no longer matches" in page and "Open the monitoring plan" in page
    assert "Make a draft binder" not in page
    page = client.post("/reports/2026/binder/", follow=True).content.decode()
    assert "The monitoring plan for 2026 no longer matches" in page


@pytest.mark.parametrize("role", ["viewer", "verifier"])
def test_readers_can_download_but_not_make(client, ready, role):
    org, user, *_ = ready
    made, _ = make(org, user)
    set_role(user, role)
    sign_in(client, user, org)
    assert "draft binder" not in client.get("/reports/2026/").content.decode()
    assert client.post("/reports/2026/binder/").status_code == 403
    assert client.get(f"/reports/binders/{made.id}/zip/").status_code == 200
    assert client.get(f"/reports/binders/{made.id}/").status_code == 200


def test_tenants_cannot_see_or_write_each_others_binders(client, ready, two_orgs):
    org, user, *_ = ready
    _, other, _, stranger = two_orgs
    made, _ = make(org, user)
    sign_in(client, stranger, other)
    for path in (f"/reports/binders/{made.id}/", f"/reports/binders/{made.id}/zip/"):
        assert client.get(path).status_code == 404
    assert EvidenceBinder.objects.count() == 0  # no tenant set
    with tenant(other.id):
        assert EvidenceBinder.objects.count() == 0
        values = {f.attname: getattr(made, f.attname) for f in made._meta.fields}
        values |= {"id": None, "version": 5}
        del values["id"]
        with pytest.raises(ProgrammingError, match="row-level security"), transaction.atomic():
            EvidenceBinder.objects.create(**values)


# --- other evidence ---------------------------------------------------------


def test_other_evidence_has_no_number_to_confirm(client, two_orgs):
    org, _, user, _ = two_orgs
    sign_in(client, user, org)
    doc = add(org, user, "stamp.jpg", JPEG, Kind.EVIDENCE)
    page = client.get(f"/documents/{doc.id}/").content.decode()
    assert "every evidence binder" in page and "Add a number" not in page
    assert "for the evidence binder" in client.get("/documents/").content.decode()
