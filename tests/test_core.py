import re
import smtplib

import pytest
from django.core import mail
from django.db import connection, transaction
from django.db.utils import DatabaseError, ProgrammingError

from core import audit, otp
from core.models import AuditEvent, LoginCode, User
from core.tenancy import tenant

pytestmark = pytest.mark.django_db


def code_from_mail():
    return re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)


# --- tenant isolation -------------------------------------------------------


def test_app_role_cannot_bypass_rls():
    with connection.cursor() as c:
        c.execute("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
        assert c.fetchone()[0] is False, "DB role is superuser/BYPASSRLS: RLS would be skipped"


def test_tenant_sees_only_its_rows(two_orgs):
    a, b, *_ = two_orgs
    with tenant(a.id):
        assert list(AuditEvent.objects.values_list("action", flat=True)) == ["test.a"]
    with tenant(b.id):
        assert list(AuditEvent.objects.values_list("action", flat=True)) == ["test.b"]


def test_no_tenant_sees_nothing(two_orgs):
    assert AuditEvent.objects.count() == 0
    with connection.cursor() as c:
        c.execute("SELECT count(*) FROM core_auditevent")  # raw SQL is filtered too
        assert c.fetchone()[0] == 0


def test_cannot_write_into_another_tenant(two_orgs):
    a, b, ua, _ = two_orgs
    with (
        tenant(a.id),
        pytest.raises(ProgrammingError, match="row-level security"),
        transaction.atomic(),
    ):
        audit.record(b, ua, "sneaky")


def test_web_request_scoped_to_chosen_org(client, two_orgs):
    _, b, ua, _ = two_orgs
    client.force_login(ua)
    session = client.session
    session["org_id"] = str(b.id)  # not ua's org: must be ignored
    session.save()
    r = client.get("/")
    assert b"Choose a company" in r.content
    assert b"B Steel" not in r.content and b"test.b" not in r.content


# --- audit log --------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE core_auditevent SET action = 'x'",
        "DELETE FROM core_auditevent",
        "TRUNCATE core_auditevent",
    ],
)
def test_audit_log_is_append_only(two_orgs, sql):
    a, *_ = two_orgs
    with (
        tenant(a.id),
        pytest.raises(DatabaseError, match="append-only"),
        transaction.atomic(),
        connection.cursor() as c,
    ):
        c.execute("SET CONSTRAINTS ALL IMMEDIATE")  # let TRUNCATE run inside the test transaction
        c.execute(sql)


# --- OTP login ----------------------------------------------------------------


def test_otp_login_flow(client, two_orgs):
    a, *_ = two_orgs
    client.post("/login/", {"email": "A@Example.com "})
    r = client.post("/login/verify/", {"code": code_from_mail()})
    assert r.status_code == 302
    r = client.get("/")
    assert b"A Steel" in r.content and b"session.start" in r.content
    with tenant(a.id):
        assert AuditEvent.objects.filter(action="session.start").exists()


def test_unknown_email_gets_no_code_and_same_page(client):
    r = client.post("/login/", {"email": "nobody@example.com"})
    assert r.status_code == 302 and mail.outbox == []


def test_wrong_code_locks_after_max_attempts(two_orgs):
    otp.issue_code("a@example.com")
    good = code_from_mail()
    bad = "000000" if good != "000000" else "111111"
    for _ in range(otp.MAX_ATTEMPTS):
        assert otp.verify_code("a@example.com", bad) is None
    assert otp.verify_code("a@example.com", good) is None


def test_code_works_once_and_new_code_replaces_old(two_orgs):
    otp.issue_code("a@example.com")
    first = code_from_mail()
    otp.issue_code("a@example.com")
    second = code_from_mail()
    if first != second:
        assert otp.verify_code("a@example.com", first) is None
    assert otp.verify_code("a@example.com", second).email == "a@example.com"
    assert otp.verify_code("a@example.com", second) is None


def test_codes_stored_hashed(two_orgs):
    otp.issue_code("a@example.com")
    assert code_from_mail() not in LoginCode.objects.get().code_hash


# --- when the mail server fails ---------------------------------------------


@pytest.fixture
def mail_down(monkeypatch):
    def fail(*args, **kwargs):
        raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

    monkeypatch.setattr("core.otp.send_mail", fail)


def test_a_failed_login_email_is_logged_and_the_page_says_the_same(
    client, two_orgs, mail_down, caplog
):
    r = client.post("/login/", {"email": "a@example.com"})
    assert r.status_code == 302 and r.url == "/login/verify/"
    assert not LoginCode.objects.exists()  # nothing to guess at, and no hit on the hourly limit
    assert "A code email wasn't sent" in caplog.text and "unexpectedly closed" in caplog.text


def test_a_failed_send_doesnt_count_against_the_limit(two_orgs, monkeypatch):
    calls = []
    real = otp.send_mail

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) <= 5:
            raise smtplib.SMTPException("Throttling")
        return real(*args, **kwargs)

    monkeypatch.setattr("core.otp.send_mail", flaky)
    for _ in range(5):
        otp.issue_code("a@example.com")
    otp.issue_code("a@example.com")
    assert otp.verify_code("a@example.com", code_from_mail()).email == "a@example.com"


def test_the_admin_has_no_password_page(client, two_orgs):
    boss = User.objects.create_superuser("boss@example.com", "a-password")
    assert client.get("/admin/", follow=True).redirect_chain[-1][0] == "/login/"
    tried = {"username": "boss@example.com", "password": "a-password"}
    assert client.post("/admin/login/", tried).url == "/login/"
    assert "_auth_user_id" not in client.session
    client.force_login(boss)
    assert client.get("/admin/").status_code == 200
