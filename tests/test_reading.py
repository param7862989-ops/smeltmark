import io
import json
import urllib.error
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.db import connection, transaction
from django.db.utils import ProgrammingError
from django.utils import timezone
from kombu.exceptions import OperationalError
from PIL import Image
from samples import BILL, PDF, add, add_process, set_role, sign_in, upload

from capture import gemini, reading
from capture.models import ActivityRecord, Reading, SourceDocument
from capture.tasks import read_document
from core.models import AuditEvent
from core.tenancy import tenant

pytestmark = pytest.mark.django_db

FUEL, MATERIAL = SourceDocument.Kind.FUEL_INVOICE, SourceDocument.Kind.MATERIAL_INVOICE


def number(item="electricity", quantity="4,12,350", unit="KWH", line=None, page=1):
    line = f"{unit} {quantity}" if line is None else line
    return {"item": item, "quantity": quantity, "unit": unit, "line": line, "page": page}


def answer(*numbers, start="2026-10-01", end="2026-10-31", dated="2026-11-05"):
    return {"numbers": list(numbers), "period_start": start, "period_end": end, "dated": dated}


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr("capture.forms.localdate", lambda: date(2026, 12, 17))


@pytest.fixture
def ai(settings, monkeypatch):
    """Bill reading switched on, with a stand-in for Gemini and for the queue."""
    settings.GEMINI_API_KEY = "test-key"
    ai = SimpleNamespace(answer=answer(number()), asked=[], queued=[])

    def ask(question, pictures, schema):
        ai.asked.append((question, pictures, schema))
        if isinstance(ai.answer, Exception):
            raise ai.answer
        return ai.answer

    monkeypatch.setattr(gemini, "ask", ask)
    monkeypatch.setattr(read_document, "apply_async", lambda args, **kw: ai.queued.append(args))
    return ai


@pytest.fixture
def read(ai, django_capture_on_commit_callbacks):
    """Add a document and let the worker read it."""

    def read(org, user, **kw):
        with django_capture_on_commit_callbacks(execute=True):
            doc = add(org, user, **kw)
        for args in ai.queued:
            read_document.apply(args)
        ai.queued.clear()
        return doc

    return read


def attempts(org):
    with tenant(org.id):
        return list(Reading.objects.all())


def events(org, action):
    with tenant(org.id):
        return list(AuditEvent.objects.filter(action=action))


# --- tenant isolation -------------------------------------------------------


def test_tenants_cannot_see_each_others_readings(two_orgs, read):
    a, b, ua, ub = two_orgs
    read(a, ua)
    read(b, ub)
    with connection.cursor() as c:
        for org in (a, b):
            with tenant(org.id):
                c.execute("SELECT organisation_id FROM capture_reading")
                assert c.fetchall() == [(org.id,)]
        c.execute("SELECT count(*) FROM capture_reading")  # no tenant set: fail closed
        assert c.fetchone()[0] == 0


def test_cannot_write_a_reading_into_another_tenant(two_orgs):
    a, b, ua, _ = two_orgs
    doc = add(a, ua)
    with (
        tenant(a.id),
        pytest.raises(ProgrammingError, match="row-level security"),
        transaction.atomic(),
    ):
        Reading.objects.create(organisation=b, document=doc, asked_by=ua)


def test_a_job_for_the_wrong_tenant_reads_nothing(two_orgs, ai):
    a, b, ua, _ = two_orgs
    add(a, ua)
    (row,) = attempts(a)
    read_document.apply([str(b.id), str(row.id)])
    assert ai.asked == [] and attempts(a)[0].status == "waiting"


def test_the_worker_leaves_no_tenant_set(two_orgs, read):
    a, _, ua, _ = two_orgs
    read(a, ua)
    assert SourceDocument.objects.count() == Reading.objects.count() == 0


def test_other_tenants_readings_are_not_found(client, two_orgs, read):
    a, b, ua, ub = two_orgs
    doc = read(a, ua)
    sign_in(client, ub, b)
    assert client.get(f"/documents/{doc.id}/reading/").status_code == 404
    assert client.post(f"/documents/{doc.id}/read/").status_code == 404


# --- asking the worker ------------------------------------------------------


def test_uploading_a_bill_queues_one_reading_with_ids_only(
    client, two_orgs, ai, django_capture_on_commit_callbacks
):
    a, _, ua, _ = two_orgs
    sign_in(client, ua, a)
    with django_capture_on_commit_callbacks(execute=True):
        client.post("/documents/add/", {"kind": BILL, "files": [upload()]})
    (row,) = attempts(a)
    assert ai.queued == [[str(a.id), str(row.id)]] and ai.asked == []
    assert b"being read" in client.get("/documents/").content


def test_logs_are_not_read_and_nothing_is_without_a_key(two_orgs, ai, settings):
    a, _, ua, _ = two_orgs
    add(a, ua, kind=SourceDocument.Kind.PRODUCTION_LOG)
    settings.GEMINI_API_KEY = ""
    add(a, ua, content=PDF + b"2")
    assert attempts(a) == []


def test_upload_works_when_the_queue_is_down(client, two_orgs, ai, monkeypatch):
    a, _, ua, _ = two_orgs
    add_process(a)

    def down(*args, **kw):
        raise OperationalError("connection refused")

    monkeypatch.setattr(read_document, "apply_async", down)
    # Outside tests there is no open transaction here, so this runs at once, inside the request.
    monkeypatch.setattr(transaction, "on_commit", lambda callback: callback())
    sign_in(client, ua, a)
    r = client.post("/documents/add/", {"kind": BILL, "files": [upload()]}, follow=True)
    assert b"1 document added" in r.content
    (row,) = attempts(a)
    assert (row.status, row.problem) == ("failed", reading.NOT_WORKING)
    page = client.get(f"/documents/{row.document_id}/").content
    assert b"Try reading it again" in page and b'name="quantity"' in page


def test_asking_twice_reads_once(client, two_orgs, ai):
    a, _, ua, _ = two_orgs
    doc = add(a, ua)
    sign_in(client, ua, a)
    client.post(f"/documents/{doc.id}/read/")
    assert len(attempts(a)) == 1


def test_a_stalled_reading_can_be_asked_for_again(client, two_orgs, ai):
    a, _, ua, _ = two_orgs
    add_process(a)
    doc = add(a, ua)
    sign_in(client, ua, a)
    url = f"/documents/{doc.id}/"
    assert client.get(f"{url}reading/").json() == {"waiting": True}
    assert b"Reading this document for you" in client.get(url).content
    with tenant(a.id):
        Reading.objects.update(asked_at=timezone.now() - reading.STALLED - timedelta(seconds=1))
    assert client.get(f"{url}reading/").json() == {"waiting": False}
    assert b"Try reading it again" in client.get(url).content
    assert b"being read" not in client.get("/documents/").content
    client.post(f"{url}read/")
    assert [r.status for r in attempts(a)] == ["waiting", "failed"]


def test_documents_added_before_the_key_can_be_read(client, two_orgs, ai, settings):
    a, _, ua, _ = two_orgs
    add_process(a)
    settings.GEMINI_API_KEY = ""
    doc = add(a, ua)
    sign_in(client, ua, a)
    assert b"with AI" not in client.get(f"/documents/{doc.id}/").content
    settings.GEMINI_API_KEY = "test-key"
    assert b"Read this document with AI" in client.get(f"/documents/{doc.id}/").content
    client.post(f"/documents/{doc.id}/read/")
    assert len(attempts(a)) == 1


# --- doing the reading ------------------------------------------------------


def test_a_reading_is_only_a_suggestion_until_a_person_confirms(client, two_orgs, read):
    a, _, ua, _ = two_orgs
    p = add_process(a)
    doc = read(a, ua)
    with tenant(a.id):
        assert not ActivityRecord.objects.exists()
    sign_in(client, ua, a)
    assert b"ready to check" in client.get("/documents/").content
    r = client.get(f"/documents/{doc.id}/")
    assert r.context["form"].initial == {
        "item": "electricity",
        "quantity": "4,12,350",  # as printed
        "unit": "kWh",
        "month": date(2026, 10, 1),
    }
    assert b"KWH 4,12,350" in r.content and b"Nothing recorded yet" in r.content

    # the person corrects it, and the log keeps both
    form = {"item": "electricity", "unit": "kWh", "month": "2026-10-01", "process": str(p.id)}
    client.post(f"/documents/{doc.id}/entries/", form | {"quantity": "4,12,530"})
    with tenant(a.id):
        assert ActivityRecord.objects.get().quantity == Decimal(412530)
    (event,) = events(a, "entry.add")
    assert event.details["read"]["quantity"] == "412350"
    assert event.details["after"]["quantity"] == "412530"
    (event,) = events(a, "document.read")
    assert event.actor == ua and event.details["document"] == str(doc.id)
    page = client.get(f"/documents/{doc.id}/").content
    assert b"Check this number" not in page and b"Add a number" in page


def test_several_items_are_checked_one_at_a_time(client, two_orgs, read, ai):
    a, _, ua, _ = two_orgs
    p = add_process(a)
    ai.answer = answer(number("diesel", "2,000", "LTR"), number("lpg", "228", "KGS"))
    doc = read(a, ua, kind=FUEL)
    sign_in(client, ua, a)
    url = f"/documents/{doc.id}/"
    r = client.get(url)
    assert (
        b"Found, not confirmed yet" in r.content and r.context["form"].initial["item"] == "diesel"
    )
    assert client.get(f"{url}?item=lpg").context["form"].initial["quantity"] == "228"
    assert client.get(f"{url}?item=nonsense").context["form"].initial["item"] == "diesel"
    form = {"item": "diesel", "quantity": "2000", "unit": "L", "month": "2026-10-01"}
    client.post(f"{url}entries/", form | {"process": str(p.id)})
    # the next one keeps the month and process just used
    assert client.get(url).context["form"].initial == {
        "item": "lpg",
        "quantity": "228",
        "unit": "kg",
        "month": date(2026, 10, 1),
        "process": p,
    }


@pytest.mark.parametrize("role", ["viewer", "verifier"])
def test_read_only_roles_never_see_unconfirmed_numbers(client, two_orgs, read, role):
    a, _, ua, _ = two_orgs
    add_process(a)
    doc = read(a, ua)
    set_role(ua, role)
    sign_in(client, ua, a)
    assert b"4,12,350" not in client.get(f"/documents/{doc.id}/").content
    assert client.post(f"/documents/{doc.id}/read/").status_code == 403


def test_nothing_found_says_so(client, two_orgs, read, ai):
    a, _, ua, _ = two_orgs
    add_process(a)
    ai.answer = answer()
    doc = read(a, ua)
    sign_in(client, ua, a)
    r = client.get(f"/documents/{doc.id}/")
    assert b"found no numbers to record" in r.content
    assert r.context["form"].initial == {"item": "electricity"}


def test_busy_is_retried_then_given_up(two_orgs, read, ai):
    a, _, ua, _ = two_orgs
    ai.answer = gemini.Busy("HTTP 429")
    read(a, ua)
    (row,) = attempts(a)
    assert len(ai.asked) == 5
    assert (row.status, row.problem) == ("failed", reading.BUSY)


@pytest.mark.parametrize(
    "bad",
    [
        gemini.Refused("HTTP 403"),
        {"numbers": [{"item": "electricity"}]},
        {"numbers": "none"},
        answer(number(unit=None, line="x")),
    ],
)
def test_unusable_answers_fail_cleanly(client, two_orgs, read, ai, bad):
    a, _, ua, _ = two_orgs
    add_process(a)
    ai.answer = bad
    doc = read(a, ua)
    (row,) = attempts(a)
    assert (row.status, row.problem) == ("failed", reading.NOT_WORKING)
    assert events(a, "document.read") == []
    sign_in(client, ua, a)
    assert client.get(f"/documents/{doc.id}/").status_code == 200


def test_a_job_delivered_twice_is_done_once(two_orgs, read, ai):
    a, _, ua, _ = two_orgs
    read(a, ua)
    (row,) = attempts(a)
    read_document.apply([str(a.id), str(row.id)])
    assert len(ai.asked) == 1


def test_photos_are_sent_upright_and_without_their_location(two_orgs, read, ai):
    a, _, ua, _ = two_orgs
    exif = Image.Exif()
    exif[0x0112] = 6  # held sideways
    exif.get_ifd(0x8825)[1] = "N"  # GPS
    exif.get_ifd(0x8825)[2] = (21.0, 46.0, 0.0)
    photo = io.BytesIO()
    Image.new("RGB", (4000, 2000), "white").save(photo, "JPEG", exif=exif)
    read(a, ua, content=photo.getvalue())
    ((_, (picture,), _),) = ai.asked
    with Image.open(io.BytesIO(picture)) as sent:
        assert sent.size == (1200, 2400) and not sent.getexif()


def test_a_broken_photo_is_not_sent(two_orgs, read, ai):
    a, _, ua, _ = two_orgs
    read(a, ua, content=b"\xff\xd8\xff\xe0not a photo")
    assert ai.asked == [] and attempts(a)[0].problem == reading.UNREADABLE


# --- the rules that turn an answer into a suggestion ------------------------


def suggest(kind, *numbers, **kw):
    document = SimpleNamespace(kind=kind)
    return reading.suggestions(SimpleNamespace(answer=answer(*numbers, **kw), document=document))


@pytest.mark.parametrize(
    ("n", "quantity", "unit"),
    [
        (number(), "412350", "kWh"),
        (number(unit="K.W.H."), "412350", "kWh"),
        (number(unit="", line="KWH | 98,412.5 | 50 | 4,12,350"), "412350", "kWh"),
        (number(quantity="41.5", unit="MWH"), "41.5", "MWh"),
        # the unit isn't clear, so the person chooses it
        (number(unit="", line="Units consumed 4,12,350"), "412350", ""),
        (number(unit="UNITS"), "412350", ""),
        (number(unit="", line="Total 4,12,350"), "412350", ""),
        (number(unit="", line="KWH MWH 4,12,350"), "412350", ""),
        # kVAh is not energy used, whatever the AI calls it
        (number(unit="KVAH"), None, ""),
        (number(unit="KWH", line="KVAH 4,12,350"), None, ""),
        (number(unit="", line="kVA h 4,12,350"), None, ""),
        # an unknown unit must not lose its unit on the way into the form
        (number(unit="KVARH"), None, ""),
        # digits that can be read two ways, or aren't on the line they are said to be on
        (number(quantity="41,20"), None, "kWh"),
        (number(quantity="-5"), None, "kWh"),
        (number(quantity=""), None, "kWh"),
        (number(quantity="4,12,350", line="KWH 4,12,530"), None, "kWh"),
        (number(quantity="350", line="KWH 4,12,350"), None, "kWh"),
        (number(quantity="412", line="KWH 412.5"), None, "kWh"),
    ],
)
def test_electricity_rules(n, quantity, unit):
    (s,) = suggest(BILL, n)
    assert s.quantity == (quantity and Decimal(quantity)) and s.unit == unit
    assert bool(s.notes) == (quantity is None or unit == "")


@pytest.mark.parametrize(
    ("start", "end", "month"),
    [
        ("2026-10-01", "2026-10-31", date(2026, 10, 1)),
        ("2026-10-01", "2026-11-01", date(2026, 10, 1)),  # 1st to 1st
        ("2026-12-01", "2026-12-31", date(2026, 12, 1)),
        # from one month-end meter reading to the next, as on real bills from Maharashtra
        ("2026-10-31", "2026-11-30", date(2026, 11, 1)),
        ("2026-01-31", "2026-02-28", date(2026, 2, 1)),
        ("2026-09-30", "2026-11-30", None),  # two months
        ("2026-10-30", "2026-11-30", None),  # not a month end
        ("2026-09-15", "2026-10-14", None),
        ("2026-10-31", "2026-10-01", None),
        ("2025-12-01", "2025-12-31", None),  # before CBAM's definitive phase
        ("2027-01-01", "2027-01-31", None),  # the future
        ("", "", None),
        ("October", "2026-10-31", None),
    ],
)
def test_the_month_is_only_suggested_when_the_bill_settles_it(start, end, month):
    (s,) = suggest(BILL, number(), start=start, end=end)
    assert s.month == month and bool(s.notes) == (month is None)


REAL_BILLS = [
    # what Gemini copied from real bills: the line, the quantity and the unit
    ("Total Consumption 28819.000 29876.000 5250.000 204.000 178.000 180.000", "28819.000", "KWH"),
    ("Total Consumption 22040.000 27538.000 16090.000 45.000 92.000 137.000", "22040.000", "KWH"),
    ("Units 1555.000 604950.000 216400.000 53575.000 233250.000", "604950.000", "KWH"),
    ("NET KWH CONSUMPTION TO BE BILLED AT LIP RATE 40509.00", "40509.00", "KWH"),
]


@pytest.mark.parametrize(("line", "quantity", "unit"), REAL_BILLS)
def test_real_bills_from_three_states(line, quantity, unit):
    (s,) = suggest(BILL, number(quantity=quantity, unit=unit, line=line))
    assert (s.quantity, s.unit, s.notes) == (Decimal(quantity), "kWh", [])


def test_a_gas_invoice_with_its_daily_list_is_never_added_up():
    """A real one: the invoice in MMBTU, then a page with the same gas per day in SCM."""
    gas = number("natural_gas", "22,288.00", "MMBTU", "Gas Sales 22,288.00 11.0700 0.00 802.5750")
    days = [
        number("natural_gas", "40,787.56", "scm", "01/11/2018 40,787.56 9,329.32 1,510.00", 2),
        number("natural_gas", "40,772.45", "scm", "02/11/2018 40,772.45 9,332.77 1,510.00", 2),
    ]
    (s,) = suggest(FUEL, gas, *days)
    assert (s.quantity, s.unit) == (None, "")
    (s,) = suggest(FUEL, gas)
    assert (s.quantity, s.unit) == (Decimal(22288), "MMBtu")


def test_an_invoice_never_suggests_the_month():
    (s,) = suggest(FUEL, number("coal", "31.250", "MT"), dated="2026-10-09")
    assert (s.quantity, s.unit, s.month) == (Decimal("31.25"), "t", None)
    assert "dated 9 October 2026" in s.notes[0]


def test_lines_of_the_same_item_are_added_up():
    scrap = [number("scrap", "12.540", "MTS"), number("scrap", "8.200", "MT")]
    s, other = suggest(MATERIAL, *scrap, number("sponge_iron", "24.6", "MT"))
    assert (s.quantity, s.unit, len(s.lines)) == (Decimal("20.74"), "t", 2)
    assert other.quantity == Decimal("24.6")
    # unless one of them could be the total of the others
    (s,) = suggest(MATERIAL, *scrap, number("scrap", "20.740", "MTS"))
    assert s.quantity is None
    # or they are in different units
    (s,) = suggest(MATERIAL, scrap[0], number("scrap", "800", "KGS"))
    assert (s.quantity, s.unit) == (None, "")


def test_items_that_do_not_belong_are_ignored():
    assert suggest(FUEL, number("other"), number("electricity"), number("plutonium")) == []


# --- talking to Gemini ------------------------------------------------------


@pytest.fixture
def wire(settings, monkeypatch):
    settings.GEMINI_API_KEY = "secret-key"
    wire = SimpleNamespace(requests=[], reply={})

    def urlopen(request, timeout):
        wire.requests.append(request)
        if isinstance(wire.reply, Exception):
            raise wire.reply
        return io.BytesIO(json.dumps(wire.reply).encode())

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    return wire


def reply(text, status="completed"):
    thought = {"type": "thought", "signature": "x"}
    output = {"type": "model_output", "content": [{"type": "text", "text": text}]}
    return {"status": status, "steps": [thought, output]}


def test_gemini_is_told_not_to_keep_the_bill(wire):
    wire.reply = reply('{"numbers": []}')
    assert gemini.ask("What?", [b"page"], {"type": "object"}) == {"numbers": []}
    (request,) = wire.requests
    assert json.loads(request.data)["store"] is False
    assert "secret-key" not in request.full_url and b"secret-key" not in request.data


@pytest.mark.parametrize(
    ("problem", "error"),
    [
        (urllib.error.HTTPError("", 429, "", {}, None), gemini.Busy),
        (urllib.error.HTTPError("", 503, "", {}, None), gemini.Busy),
        (TimeoutError(), gemini.Busy),
        (urllib.error.URLError("no route"), gemini.Busy),
        (urllib.error.HTTPError("", 400, "", {}, None), gemini.Refused),
        (urllib.error.HTTPError("", 403, "", {}, None), gemini.Refused),
        ({}, gemini.Refused),
        (reply("not json"), gemini.Refused),
        (reply("[]"), gemini.Refused),
        (reply('{"numbers": []}', status="incomplete"), gemini.Refused),
    ],
)
def test_gemini_problems(wire, problem, error):
    wire.reply = problem
    with pytest.raises(error):
        gemini.ask("What?", [b"page"], {})


# --- which coal -------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "item"),
    [
        ("Non-Coking Coal G11 31.250 MT", "non_coking_coal"),
        ("NON COKING COAL 31.250 MT", "non_coking_coal"),
        ("Coking coal (washery grade) 31.250 MT", "coking_coal"),
        ("LIGNITE 31.250 MT", "lignite"),
        ("ROM Coal G11 31.250 MT", "coal"),  # the type isn't printed, so the person chooses
        ("Semi-coking coal 31.250 MT", "coal"),
        ("Coking / non-coking coal 31.250 MT", "coal"),
    ],
)
def test_coal_gets_its_type_only_from_the_printed_line(line, item):
    (s,) = suggest(FUEL, number("coal", "31.250", "MT", line=line))
    assert (s.item, s.quantity) == (item, Decimal("31.25"))
    assert ("item" in s.initial()) == (item != "coal")
    assert any("which type of coal" in n for n in s.notes) == (item == "coal")


def test_the_ai_is_not_asked_to_decide_the_type_of_coal():
    asked = str(reading._schema(FUEL))
    assert "'coal'" in asked and "coking" not in asked and "lignite" not in asked


def test_two_types_of_coal_on_one_invoice_are_two_numbers():
    lines = [number("coal", "5", "MT", line=f"{t} 5 MT") for t in ("Lignite", "Coking coal")]
    assert [s.item for s in suggest(FUEL, *lines)] == ["lignite", "coking_coal"]


def test_coal_of_unknown_type_is_settled_once_a_type_is_confirmed(client, two_orgs, ai, read):
    a, _, ua, _ = two_orgs
    ai.answer = answer(number("coal", "31.250", "MT", line="ROM Coal 31.250 MT"))
    doc, p = read(a, ua, kind=FUEL), add_process(a)
    sign_in(client, ua, a)
    page = client.get(f"/documents/{doc.id}/")
    assert "item" not in page.context["form"].initial
    entry = {"item": "lignite", "quantity": "31.250", "unit": "t", "month": "2026-10-01"}
    client.post(f"/documents/{doc.id}/entries/", entry | {"process": str(p.id)})
    assert client.get(f"/documents/{doc.id}/").context["to_check"] == []
    (event,) = events(a, "entry.add")
    assert event.details["read"]["item"] == "coal"
