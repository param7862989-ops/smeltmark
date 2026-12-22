"""Links that show one person outside the company one thing, until a set day."""

import io
import re
import uuid
import zipfile
from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from django.core import mail
from django.core.files.storage import default_storage
from django.db import IntegrityError, connection, transaction
from django.db.utils import ProgrammingError
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from samples import set_role, sign_in
from test_binder import filled, ready
from test_emissions import plant, today
from test_reports import change

from capture import binder, reports, shares, urls
from capture.models import EmissionsReport, EvidenceBinder, ShareLink, YearDetails
from core.models import AuditEvent, LoginCode, Organisation
from core.tenancy import tenant

pytestmark = pytest.mark.django_db
__all__ = ["filled", "plant", "ready", "today"]  # fixtures


@pytest.fixture
def made(ready):
    """A plant with a report and a binder."""
    org, user, *_ = ready
    with tenant(org.id):
        binder.make(org, user, 2026)
    return org, user


def form(org, kind, **more):
    with tenant(org.id):
        model = EvidenceBinder if kind == "binder" else EmissionsReport
        what = f"{kind}-{model.objects.first().id}"
    return {"what": what, "name": "Anna Berg", "email": "Anna@Verifier.example", "days": 30} | more


def share(client, org, user, kind="report", **more):
    """Make a link as the company, and give back its row and its address."""
    sign_in(client, user, org)
    html = client.post("/shares/", form(org, kind, **more), follow=True).content.decode()
    with tenant(org.id):
        link = ShareLink.objects.first()
    url = re.search(rf'id="link-{link.id}" value="([^"]+)"', html)[1]
    return link, urlsplit(url).path


def code():
    return re.search(r"code is (\d{8})\.", mail.outbox[-1].body)[1]


@pytest.fixture
def visitor():
    """Someone else's browser, with no account."""
    return Client()


def come_in(visitor, url):
    assert visitor.post(url).status_code == 302
    return visitor.post(url, {"code": code()}, follow=True)


def events(org, *actions):
    with tenant(org.id):
        rows = AuditEvent.objects.filter(action__in=actions).order_by("id")
        return [(e.action, e.actor_id, e.details.get("file")) for e in rows]


# --- making one -------------------------------------------------------------


def test_make_a_link_and_see_it(client, made):
    org, user = made
    link, url = share(client, org, user)
    assert (link.name, link.email, link.binder) == ("Anna Berg", "anna@verifier.example", None)
    assert abs(link.expires_at - timezone.now() - timedelta(days=30)) < timedelta(minutes=1)
    html = client.get("/shares/").content.decode()
    assert "Summary of emissions report 2026, version 1, draft" in html
    assert "Not opened yet" in html and url in html
    assert '"/shares/"' in client.get("/reports/").content.decode()
    with tenant(org.id):
        event = AuditEvent.objects.get(action="share.add")
    assert (event.actor, event.details["email"]) == (user, "anna@verifier.example")
    assert url.split("/")[2] not in str(event.details)  # the address itself is never stored


@pytest.mark.parametrize(
    "wrong", [{"what": ""}, {"what": "report-x"}, {"email": "x"}, {"name": ""}, {"days": 365}]
)
def test_a_wrong_form_makes_nothing(client, made, wrong):
    org, user = made
    sign_in(client, user, org)
    html = client.post("/shares/", form(org, "report") | wrong).content.decode()
    assert 'class="problem"' in html
    with tenant(org.id):
        assert not ShareLink.objects.exists()


def test_nothing_to_share_yet(client, plant):
    org, user, *_ = plant
    sign_in(client, user, org)
    html = client.get("/shares/").content.decode()
    assert "first." in html and "Make the link</button>" not in html


def test_a_link_leads_to_exactly_one_thing(made):
    org, user = made
    with tenant(org.id):
        both = {"binder": EvidenceBinder.objects.get(), "report": EmissionsReport.objects.get()}
        for things in ({}, both):
            with pytest.raises(IntegrityError, match="shares_one_thing"), transaction.atomic():
                ShareLink.objects.create(
                    organisation=org, made_by=user, expires_at=timezone.now(), **things
                )


@pytest.mark.parametrize("role", ["viewer", "verifier"])
def test_read_only_roles_see_who_has_links_but_cant_use_or_make_them(client, made, role):
    org, user = made
    link, url = share(client, org, user)
    set_role(user, role)
    html = client.get("/shares/").content.decode()
    assert "Anna Berg" in html and url not in html and "<form method" not in html.split("<main>")[1]
    assert client.post("/shares/", form(org, "report")).status_code == 403
    assert client.post(f"/shares/{link.id}/withdraw/").status_code == 403


# --- opening one ------------------------------------------------------------


def test_a_buyer_opens_the_summary_and_nothing_else(client, visitor, made):
    org, user = made
    _, url = share(client, org, user)
    first = visitor.get(url)
    html = first.content.decode()
    assert "A Steel shared a file with you" in html and "a•••@verifier.example" in html
    assert "anna@" not in html and "2026" not in html
    assert mail.outbox == []  # only a person pressing the button sends a code
    assert events(org, "share.view") == []

    html = come_in(visitor, url).content.decode()
    assert mail.outbox[-1].to == ["anna@verifier.example"]
    assert "Summary of the emissions report" in html and "This is a draft" in html
    assert "Article 8(1)" in html and "binder" not in html.lower()
    answer = visitor.get(url + "summary/")
    assert answer["Content-Type"] == "application/pdf"
    assert answer["Cache-Control"] == "private, no-store"
    with tenant(org.id):
        wanted = EmissionsReport.objects.get().summary_sha256
    assert reports.fingerprint(b"".join(answer.streaming_content)) == wanted
    for name in ("report", "binder", "index", "plan", "eu-file"):
        assert visitor.get(f"{url}{name}/").status_code == 404
    for page in ("/reports/", "/documents/", "/shares/"):
        assert visitor.get(page).status_code == 302  # still no account
    assert events(org, "share.view", "share.download") == [
        ("share.view", None, None),
        ("share.download", None, "Summary of the emissions report"),
    ]


def test_a_verifier_opens_the_binder(client, visitor, made):
    org, user = made
    _, url = share(client, org, user, "binder")
    html = come_in(visitor, url).content.decode()
    assert "Evidence binder 2026, version 1" in html and "Article 8(1)" not in html
    for name in ("index", "report", "plan"):
        assert b"".join(visitor.get(f"{url}{name}/").streaming_content)[:5] == b"%PDF-"
    data = b"".join(visitor.get(url + "binder/").streaming_content)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.testzip() is None and len(z.namelist()) > 3
    assert len(events(org, "share.download")) == 4


def test_the_company_sees_who_opened_what(client, visitor, made):
    org, user = made
    _, url = share(client, org, user, "binder")
    come_in(visitor, url)
    visitor.get(url + "index/")
    html = client.get("/shares/").content.decode()
    assert "Last opened" in html and "opened the page" in html
    assert "downloaded index of the binder" in html
    activity = client.get("/").content.decode()
    assert "anna@verifier.example" in activity and "share.download" in activity


# --- keeping others out -----------------------------------------------------


def test_the_files_need_the_code(client, visitor, made):
    org, user = made
    _, url = share(client, org, user)
    assert visitor.get(url + "summary/").url == url
    visitor.post(url)
    wrong = "00000000" if code() != "00000000" else "11111111"
    answer = visitor.post(url, {"code": wrong})
    assert "wrong or has expired" in answer.content.decode()
    assert visitor.get(url + "summary/").status_code == 302
    for _ in range(4):
        visitor.post(url, {"code": wrong})
    assert visitor.post(url, {"code": code()}).status_code == 200  # five tries, then it is dead
    assert events(org, "share.view", "share.download") == []


def test_a_code_opens_only_its_own_link_and_never_logs_in(client, visitor, made):
    org, user = made
    link, url = share(client, org, user, email=user.email)
    _, other = share(client, org, user, "binder", email=user.email)
    visitor.post(url)
    right = code()
    assert visitor.post(other, {"code": right}).status_code == 200
    for email in (user.email, f"share:{link.id}"):
        visitor.post("/login/", {"email": email})
        assert b"wrong or has expired" in visitor.post("/login/verify/", {"code": right}).content
    assert "_auth_user_id" not in visitor.session
    assert right not in LoginCode.objects.filter(email=f"share:{link.id}").get().code_hash


def test_only_five_codes_an_hour(client, visitor, made):
    org, user = made
    _, url = share(client, org, user)
    for _ in range(5):
        assert visitor.post(url).status_code == 302
    assert "Too many codes" in visitor.post(url).content.decode()
    assert len(mail.outbox) == 5


def test_the_code_is_asked_for_again_after_half_a_day(client, visitor, made, monkeypatch):
    org, user = made
    _, url = share(client, org, user)
    come_in(visitor, url)
    now = timezone.now().timestamp()
    monkeypatch.setattr("capture.share_views.time.time", lambda: now + 12 * 3600 + 60)
    assert visitor.get(url + "summary/").url == url
    assert "Email me a code" in visitor.get(url).content.decode()


def test_withdrawing_stops_someone_who_is_already_in(client, visitor, made):
    org, user = made
    link, url = share(client, org, user)
    come_in(visitor, url)
    client.post(f"/shares/{link.id}/withdraw/")
    for page in (url, url + "summary/"):
        answer = visitor.get(page)
        assert answer.status_code == 410 and b"This link has ended" in answer.content
    html = client.get("/shares/").content.decode()
    assert "Withdrawn" in html and url not in html
    client.post(f"/shares/{link.id}/withdraw/")  # twice changes nothing
    assert len(events(org, "share.withdraw")) == 1


def test_a_link_ends_on_its_day(client, visitor, made):
    org, user = made
    _, url = share(client, org, user)
    come_in(visitor, url)
    change(org, ShareLink, expires_at=timezone.now() - timedelta(seconds=1))
    assert visitor.get(url + "summary/").status_code == 410
    mail.outbox.clear()
    assert visitor.post(url).status_code == 410 and mail.outbox == []
    assert "Ended" in client.get("/shares/").content.decode()


def test_a_changed_address_opens_nothing(client, visitor, made, two_orgs):
    org, user = made
    link, url = share(client, org, user)
    token = url.split("/")[2]
    body, signature = token.split(".")
    other = ShareLink(id=link.id, organisation_id=two_orgs[1].id)  # signed, for another company
    unknown = ShareLink(id=uuid.uuid4(), organisation_id=org.id)
    for bad in (
        body,
        f"{body[::-1]}.{signature}",
        f"{body}.{signature[:-1]}",
        "x.y",
        shares.token(other),
        shares.token(unknown),
    ):
        answer = visitor.get(f"/share/{bad}/")
        assert answer.status_code == 404 and b"This link doesn't work" in answer.content


def test_a_link_works_whoever_is_signed_in(client, visitor, made, two_orgs):
    """The visitor has an account at another company: they see the link, and their own menu and
    rows stay out of it."""
    org, user = made
    _, other, _, stranger = two_orgs
    _, url = share(client, org, user)
    sign_in(visitor, stranger, other)
    html = come_in(visitor, url).content.decode()
    assert "A Steel" in html and "B Steel" not in html and "Monthly data" not in html
    assert b"A Steel" not in visitor.get("/reports/").content
    assert events(other, "share.view") == []


def test_tenants_cannot_see_or_write_each_others_links(client, made, two_orgs):
    org, user = made
    _, other, _, stranger = two_orgs
    link, _ = share(client, org, user)
    with connection.cursor() as c:
        for who, count in ((org.id, 1), (other.id, 0), (None, 0)):
            with tenant(who):
                c.execute("SELECT count(*) FROM capture_sharelink")
                assert c.fetchone()[0] == count
    with tenant(org.id):
        report = EmissionsReport.objects.get()
        with pytest.raises(ProgrammingError, match="row-level security"), transaction.atomic():
            ShareLink.objects.create(
                organisation=other, made_by=user, report=report, expires_at=timezone.now()
            )
    sign_in(client, stranger, other)
    assert b"Anna Berg" not in client.get("/shares/").content
    assert client.post(f"/shares/{link.id}/withdraw/").status_code == 404
    data = form(org, "report")
    client.post("/shares/", data)
    with tenant(other.id):
        assert not ShareLink.objects.exists()  # A's report isn't a choice


def test_every_other_page_needs_an_account(visitor):
    dummy = {"UUIDConverter": uuid.uuid4(), "IntConverter": 2026}
    found = 0
    for pattern in urls.urlpatterns:
        if pattern.name in ("share", "share_file"):
            continue
        kinds = pattern.pattern.converters.items()
        url = reverse(pattern.name, kwargs={k: dummy.get(type(c).__name__, "x") for k, c in kinds})
        for answer in (visitor.get(url), visitor.post(url)):
            assert answer.status_code == 405 or answer.url.startswith("/login/"), url
        found += 1
    assert found > 40


# --- the rest ---------------------------------------------------------------


def test_a_newer_version_is_pointed_out(client, made):
    org, user = made
    _, url = share(client, org, user)
    assert "newer version" not in client.get("/shares/").content.decode()
    with tenant(org.id):
        YearDetails.objects.update(gaps="March was estimated.")
        assert reports.make(org, user, 2026)[0].version == 2
    html = client.get("/shares/").content.decode()
    assert "newer version" in html and url in html


def test_a_damaged_binder_says_so_and_isnt_logged(client, visitor, made, media):
    org, user = made
    _, url = share(client, org, user, "binder")
    come_in(visitor, url)
    with tenant(org.id):
        name = EvidenceBinder.objects.get().plan.file.name
    (media / name).chmod(0o644)
    (media / name).write_bytes(default_storage.open(name).read() + b"x")
    html = visitor.get(url + "binder/", follow=True).content.decode()
    assert "can't be opened" in html.replace("&#x27;", "'") and name not in html
    assert events(org, "share.download") == []


def test_a_company_name_with_braces_gets_through(client, visitor, made):
    org, user = made
    Organisation.objects.filter(pk=org.pk).update(name="A {0} <Steel>")
    _, url = share(client, org, user)
    html = come_in(visitor, url).content.decode()
    assert "A {0} &lt;Steel&gt;" in html and "A {0} <Steel>" in mail.outbox[-1].body


def test_a_failed_email_says_so_and_sends_nothing(client, visitor, made, monkeypatch):
    org, user = made
    link, url = share(client, org, user)

    def fail(*args, **kwargs):
        raise OSError("Network is unreachable")

    monkeypatch.setattr("core.otp.send_mail", fail)
    html = visitor.post(url).content.decode().replace("&#x27;", "'")
    assert "The email couldn't be sent" in html and "Too many" not in html
    assert not LoginCode.objects.filter(email=f"share:{link.id}").exists()
