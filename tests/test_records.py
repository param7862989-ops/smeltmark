from datetime import date
from decimal import Decimal

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.utils import ProgrammingError
from samples import PDF, add, add_process, set_role, sign_in

from capture.models import ITEMS, ActivityRecord, Installation, Process
from cbam_engine import q
from core.models import AuditEvent
from core.tenancy import tenant

pytestmark = pytest.mark.django_db

OCT = date(2026, 10, 1)


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr("capture.forms.localdate", lambda: date(2026, 12, 17))
    monkeypatch.setattr("capture.record_views.localdate", lambda: date(2026, 12, 17))


def entry(process, **kw):
    """Form data for one entry."""
    return {
        "month": "2026-10-01",
        "process": str(process.id),
        "item": "electricity",
        "quantity": "41,200",
        "unit": "kWh",
        "note": "",
    } | kw


def record(org, user, process, document=None, **kw):
    values = {
        "month": OCT,
        "item": "electricity",
        "quantity": Decimal(41200),
        "unit": "kWh",
        "note": "" if document else "Read from the main meter",
    } | kw
    with tenant(org.id), transaction.atomic():
        return ActivityRecord.objects.create(
            organisation=org, process=process, document=document, confirmed_by=user, **values
        )


def records(org):
    with tenant(org.id):
        return list(ActivityRecord.objects.select_related("process", "document", "confirmed_by"))


# --- tenant isolation -------------------------------------------------------


def test_tenants_cannot_see_each_others_plant_or_numbers(two_orgs):
    a, b, ua, ub = two_orgs
    record(a, ua, add_process(a))
    record(b, ub, add_process(b))
    for table in ("installation", "process", "activityrecord"):
        with connection.cursor() as c:
            for org in (a, b):
                with tenant(org.id):
                    c.execute(f"SELECT organisation_id FROM capture_{table}")
                    assert c.fetchall() == [(org.id,)]
            c.execute(f"SELECT count(*) FROM capture_{table}")  # no tenant set: fail closed
            assert c.fetchone()[0] == 0


@pytest.mark.parametrize("model", [Installation, Process, ActivityRecord])
def test_cannot_write_into_another_tenant(two_orgs, model):
    a, b, ua, _ = two_orgs
    p = add_process(a)
    row = {
        Installation: {"name": "x"},
        Process: {"installation": p.installation, "name": "x", "route": "other", "cn_codes": []},
        ActivityRecord: {
            "process": p,
            "month": OCT,
            "item": "coal",
            "quantity": 1,
            "unit": "t",
            "note": "x",
            "confirmed_by": ua,
        },
    }[model]
    with (
        tenant(a.id),
        pytest.raises(ProgrammingError, match="row-level security"),
        transaction.atomic(),
    ):
        model.objects.create(organisation=b, **row)


def test_other_tenants_rows_are_not_found_or_usable(client, two_orgs):
    a, b, ua, ub = two_orgs
    pa, pb = add_process(a, "Secret process"), add_process(b)
    doc_a, doc_b = add(a, ua), add(b, ub)
    rec = record(a, ua, pa, doc_a)
    sign_in(client, ub, b)
    for path in (f"/data/{rec.id}/", f"/plant/processes/{pa.id}/"):
        assert client.get(path).status_code == 404
        assert client.post(path, {}).status_code == 404
    assert client.post(f"/data/{rec.id}/remove/").status_code == 404
    assert client.post(f"/plant/processes/{pa.id}/remove/").status_code == 404
    assert client.post(f"/documents/{doc_a.id}/entries/", entry(pb)).status_code == 404
    r = client.post(f"/documents/{doc_b.id}/entries/", entry(pa))  # a's process on b's bill
    assert r.status_code == 200 and b"Select a valid choice" in r.content
    for page in ("/data/", "/data/2026/10/", "/plant/"):
        assert b"Secret process" not in client.get(page).content
    assert records(b) == []


# --- plant ------------------------------------------------------------------


def test_set_up_plant_and_process(client, two_orgs):
    a, _, ua, _ = two_orgs
    sign_in(client, ua, a)
    client.post("/plant/edit/", {"name": "Unit 1", "address": "GIDC, Bhavnagar"})
    r = client.post(
        "/plant/processes/add/",
        {"name": "Melting", "route": "induction_furnace", "cn_codes": "7207 11 14\n72071916, "},
        follow=True,
    )
    assert b"Melting" in r.content and b"7207 11 14" in r.content
    with tenant(a.id):
        p = Process.objects.get()
        assert p.cn_codes == ["72071114", "72071916"]
        actions = set(AuditEvent.objects.values_list("action", flat=True))
    assert {"plant.add", "process.add"} <= actions


def test_one_plant_per_company(client, two_orgs):
    a, _, ua, _ = two_orgs
    sign_in(client, ua, a)
    client.post("/plant/edit/", {"name": "Unit 1", "address": "x"})
    client.post("/plant/edit/", {"name": "Unit One", "address": "x"})  # edits, doesn't add
    with tenant(a.id):
        assert Installation.objects.get().name == "Unit One"
        event = AuditEvent.objects.get(action="plant.edit")
        assert (event.details["before"]["name"], event.details["after"]["name"]) == (
            "Unit 1",
            "Unit One",
        )


def test_process_needs_a_plant(client, two_orgs):
    a, _, ua, _ = two_orgs
    sign_in(client, ua, a)
    data = {"name": "Melting", "route": "other", "cn_codes": "72071114"}
    assert client.post("/plant/processes/add/", data).url == "/plant/"
    with tenant(a.id):
        assert not Process.objects.exists()


@pytest.mark.parametrize("codes", ["7207", "7207111", "abcdefgh", "76011000", ""])
def test_bad_cn_codes_are_refused(client, two_orgs, codes):
    a, _, ua, _ = two_orgs
    add_process(a)
    sign_in(client, ua, a)
    r = client.post(
        "/plant/processes/add/", {"name": "Rolling", "route": "rolling_mill", "cn_codes": codes}
    )
    assert r.status_code == 200 and b'class="problem"' in r.content
    with tenant(a.id):
        assert Process.objects.count() == 1


def test_duplicate_process_name_is_refused(client, two_orgs):
    a, _, ua, _ = two_orgs
    add_process(a, "Melting")
    sign_in(client, ua, a)
    data = {"name": "melting ", "route": "other", "cn_codes": "72071114"}
    assert b"already a process called Melting" in client.post("/plant/processes/add/", data).content


def test_process_with_entries_cannot_be_removed(client, two_orgs):
    a, _, ua, _ = two_orgs
    used, unused = add_process(a, "Melting"), add_process(a, "Rolling")
    record(a, ua, used)
    sign_in(client, ua, a)
    r = client.post(f"/plant/processes/{used.id}/remove/", follow=True)
    assert b"has numbers recorded" in r.content
    client.post(f"/plant/processes/{unused.id}/remove/")
    with tenant(a.id):
        assert list(Process.objects.all()) == [used]
        assert (
            AuditEvent.objects.get(action="process.remove").details["before"]["name"] == "Rolling"
        )


# --- confirming numbers from a document --------------------------------------


def test_confirm_a_number_from_a_bill(client, two_orgs):
    a, _, ua, _ = two_orgs
    doc, p = add(a, ua), add_process(a)
    sign_in(client, ua, a)
    r = client.post(f"/documents/{doc.id}/entries/", entry(p), follow=True)
    assert b"41,200 kWh" in r.content
    (rec,) = records(a)
    assert (rec.quantity, rec.unit, rec.month, rec.process) == (Decimal(41200), "kWh", OCT, p)
    assert (rec.document, rec.confirmed_by) == (doc, ua)
    with tenant(a.id):
        event = AuditEvent.objects.get(action="entry.add")
    assert event.details["after"]["quantity"] == "41200"
    assert event.details["after"]["document"] == str(doc.id)
    listing = client.get("/documents/").content
    assert b"1 number recorded" in listing and b"nothing recorded yet" not in listing


def test_document_page_asks_for_a_process_first(client, two_orgs):
    a, _, ua, _ = two_orgs
    doc = add(a, ua)
    sign_in(client, ua, a)
    html = client.get(f"/documents/{doc.id}/").content
    assert b"Set up your plant" in html and b'name="quantity"' not in html


@pytest.mark.parametrize(
    ("typed", "stored"),
    [("41200", "41200"), ("1,41,200.5", "141200.5"), ("141,200", "141200"), (" 0 ", "0")],
)
def test_quantities_as_people_type_them(client, two_orgs, typed, stored):
    a, _, ua, _ = two_orgs
    doc, p = add(a, ua), add_process(a)
    sign_in(client, ua, a)
    client.post(f"/documents/{doc.id}/entries/", entry(p, quantity=typed))
    assert [r.quantity for r in records(a)] == [Decimal(stored)]


@pytest.mark.parametrize(
    "bad",
    [
        {"quantity": "41,20"},  # could be 41.20 or 4,120: never guess
        {"quantity": "41.200,50"},
        {"quantity": "-5"},
        {"quantity": "NaN"},
        {"quantity": "1e5"},
        {"quantity": ""},
        {"unit": "t"},  # electricity is not weighed
        {"unit": "bananas"},
        {"item": "plutonium"},
        {"month": "2027-01-01"},  # the future
        {"month": "2025-12-01"},  # before CBAM's definitive phase
        {"month": "2026-10-15"},
        {"process": ""},
    ],
)
def test_bad_entries_are_refused_and_kept_on_screen(client, two_orgs, bad):
    a, _, ua, _ = two_orgs
    doc, p = add(a, ua), add_process(a)
    sign_in(client, ua, a)
    r = client.post(f"/documents/{doc.id}/entries/", entry(p, note="my note") | bad)
    assert r.status_code == 200
    assert b'class="problem"' in r.content and b"my note" in r.content
    assert records(a) == []


def test_same_number_twice_is_refused(client, two_orgs):
    a, _, ua, _ = two_orgs
    v1, p = add(a, ua), add_process(a)
    record(a, ua, p, v1)
    sign_in(client, ua, a)
    r = client.post(f"/documents/{v1.id}/entries/", entry(p))
    assert b"already has electricity for Melting in October 2026" in r.content
    # a corrected file is still the same bill
    v2 = add(a, ua, content=PDF + b"2", replaces=v1)
    r = client.post(f"/documents/{v2.id}/entries/", entry(p))
    assert b"already has electricity" in r.content
    assert len(records(a)) == 1
    # a second invoice for the same month is fine
    other = add(a, ua, content=PDF + b"3")
    client.post(f"/documents/{other.id}/entries/", entry(p))
    assert len(records(a)) == 2


def test_entries_only_go_on_the_latest_version(client, two_orgs):
    a, _, ua, _ = two_orgs
    v1, p = add(a, ua), add_process(a)
    v2 = add(a, ua, content=PDF + b"2", replaces=v1)
    sign_in(client, ua, a)
    assert b'name="quantity"' not in client.get(f"/documents/{v1.id}/").content
    assert client.post(f"/documents/{v1.id}/entries/", entry(p)).url == f"/documents/{v2.id}/"
    assert records(a) == []


def test_replacing_a_file_asks_for_its_entries_to_be_checked_again(client, two_orgs):
    a, _, ua, _ = two_orgs
    v1, p = add(a, ua), add_process(a)
    rec = record(a, ua, p, v1)
    v2 = add(a, ua, content=PDF + b"2", replaces=v1)
    sign_in(client, ua, a)
    assert b"Taken from version 1" in client.get(f"/documents/{v2.id}/").content
    client.post(f"/data/{rec.id}/", entry(p))
    assert records(a)[0].document == v2
    assert b"Taken from version 1" not in client.get(f"/documents/{v2.id}/").content


# --- manual entries ---------------------------------------------------------


def test_manual_entry_must_be_explained_and_signed(client, two_orgs):
    a, _, ua, _ = two_orgs
    p = add_process(a)
    sign_in(client, ua, a)
    for missing in ({"signed": "on"}, {"note": "Meter reading"}, {"note": "  ", "signed": "on"}):
        r = client.post("/data/add/", entry(p, **missing))
        assert r.status_code == 200 and b'class="problem"' in r.content
    assert records(a) == []
    r = client.post("/data/add/", entry(p, note="Meter reading", signed="on"))
    assert r.url == "/data/2026/10/"
    (rec,) = records(a)
    assert (rec.document, rec.note, rec.confirmed_by) == (None, "Meter reading", ua)
    r = client.post("/data/add/", entry(p, note="Again", signed="on"))
    assert b"already" in r.content and len(records(a)) == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"note": ""},  # neither a document nor an explanation
        {"quantity": Decimal(-1)},
        {"month": date(2026, 10, 2)},
    ],
)
def test_database_refuses_bad_rows_whatever_the_app_does(two_orgs, bad):
    a, _, ua, _ = two_orgs
    p = add_process(a)
    with pytest.raises(IntegrityError):
        record(a, ua, p, **bad)


def test_database_refuses_duplicates(two_orgs):
    a, _, ua, _ = two_orgs
    p, doc = add_process(a), add(a, ua)
    for document in (None, doc):
        record(a, ua, p, document)
        with pytest.raises(IntegrityError):
            record(a, ua, p, document)


# --- changing and removing --------------------------------------------------


def test_edits_and_removals_keep_the_old_value_in_the_audit_log(client, two_orgs):
    a, _, ua, _ = two_orgs
    p, doc = add_process(a), add(a, ua)
    rec = record(a, ua, p, doc)
    sign_in(client, ua, a)
    client.post(f"/data/{rec.id}/", entry(p, quantity="42,000"))
    assert records(a)[0].quantity == Decimal(42000)
    client.post(f"/data/{rec.id}/remove/")
    assert records(a) == []
    with tenant(a.id):
        edit = AuditEvent.objects.get(action="entry.edit").details
        removal = AuditEvent.objects.get(action="entry.remove").details
    assert (edit["before"]["quantity"], edit["after"]["quantity"]) == ("41200", "42000")
    assert removal["before"]["quantity"] == "42000"


# --- looking at the data ----------------------------------------------------


def test_year_and_month_pages(client, two_orgs):
    a, _, ua, _ = two_orgs
    p = add_process(a)
    record(a, ua, p, add(a, ua))
    record(a, ua, p, add(a, ua, content=PDF + b"2"), quantity=Decimal("800.5"))
    record(a, ua, p, item="coal", quantity=Decimal("12.5"), unit="t", month=date(2026, 3, 1))
    sign_in(client, ua, a)
    year = client.get("/data/").content
    assert b"42,000.5" in year and b"12.5" in year  # two bills in one month are added up
    month = client.get("/data/2026/10/").content
    assert b"41,200 kWh" in month and b"800.5 kWh" in month and b"12.5" not in month
    for missing in ("/data/2025/", "/data/2027/", "/data/2026/13/", "/data/2026/0/"):
        assert client.get(missing).status_code == 404


@pytest.mark.parametrize("role", ["viewer", "verifier"])
def test_read_only_roles_can_look_but_not_change(client, two_orgs, role):
    a, _, ua, _ = two_orgs
    p, doc = add_process(a), add(a, ua)
    rec = record(a, ua, p, doc)
    set_role(ua, role)
    sign_in(client, ua, a)
    for page in ("/data/", "/data/2026/10/", "/plant/", f"/documents/{doc.id}/"):
        r = client.get(page)
        assert r.status_code == 200 and b'name="name"' not in r.content
        assert b'name="quantity"' not in r.content and b"Edit" not in r.content
    for path in (
        "/data/add/",
        f"/data/{rec.id}/",
        f"/data/{rec.id}/remove/",
        f"/documents/{doc.id}/entries/",
        "/plant/edit/",
        "/plant/processes/add/",
        f"/plant/processes/{p.id}/",
        f"/plant/processes/{p.id}/remove/",
    ):
        assert client.post(path, entry(p)).status_code == 403
    assert records(a) == [rec]


def test_engine_units_are_known_or_listed_as_gaps():
    """Units the engine can't convert yet must be a decision, not a surprise in a run."""
    units = {u for item in ITEMS.values() for u in item.units}
    convertible = set()
    for unit in units:
        for target in ("t", "MWh"):
            try:
                q("1", unit).to(target)
                convertible.add(unit)
            except ValueError:
                pass
    assert units - convertible == {"L", "kL", "SCM", "MMBtu"}
