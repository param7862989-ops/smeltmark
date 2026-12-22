"""Withdrawing a wrong upload: the file is kept, and nothing is taken from it any more."""

from decimal import Decimal

import pytest
from django.db import connection, transaction
from django.db.utils import ProgrammingError
from samples import BILL, PDF, PNG, add, add_process, set_role, sign_in, upload

from capture import checks, documents
from capture.binder import _documents as binder_documents
from capture.models import ActivityRecord, Reading, SourceDocument, Withdrawal
from core.models import AuditEvent
from core.tenancy import tenant

pytestmark = pytest.mark.django_db
FUEL = SourceDocument.Kind.FUEL_INVOICE
EVIDENCE = SourceDocument.Kind.EVIDENCE


def withdraw(org, user, doc, reason="another plant's bill"):
    with tenant(org.id):
        return documents.withdraw(org, user, doc, reason)


def number_from(org, user, doc):
    process = add_process(org)
    with tenant(org.id):
        return ActivityRecord.objects.create(
            organisation=org,
            process=process,
            document=doc,
            confirmed_by=user,
            month="2026-03-01",
            item="electricity",
            quantity=Decimal(1),
            unit="kWh",
        )


def test_a_withdrawn_upload_is_kept_logged_and_listed_apart(client, two_orgs):
    org, _, user, _ = two_orgs
    doc = add(org, user, "wrong.pdf")
    keep = add(org, user, "right.pdf", PDF + b"2")
    sign_in(client, user, org)
    r = client.post(f"/documents/{doc.id}/withdraw/", {"reason": "  another   plant's bill "})
    assert r.status_code == 302 and r.url == "/documents/"
    with tenant(org.id):
        assert Withdrawal.objects.get().reason == "another plant's bill"
        event = AuditEvent.objects.get(action="document.withdraw")
        assert SourceDocument.objects.count() == 2
    assert event.details == {"document": str(doc.id), "reason": "another plant's bill"}
    assert "wrong.pdf was withdrawn" in client.get("/documents/").content.decode()
    html = client.get("/documents/").content.decode()
    listed, apart = html.split("Withdrawn uploads (1)")
    assert "right.pdf" in listed and "wrong.pdf" not in listed and "wrong.pdf" in apart
    page = client.get(f"/documents/{doc.id}/").content.decode().replace("&#x27;", "'")
    assert "Withdrawn</strong>" in page and "another plant's bill" in page
    assert "Add a number" not in page and "Replace this file" not in page
    assert client.get(f"/documents/{doc.id}/file/").status_code == 200
    assert "Withdraw this upload" in client.get(f"/documents/{keep.id}/").content.decode()


def test_a_document_with_numbers_cant_be_withdrawn(client, two_orgs):
    org, _, user, _ = two_orgs
    doc = add(org, user)
    number_from(org, user, doc)
    with pytest.raises(documents.Rejected, match="1 number taken from it is still recorded"):
        withdraw(org, user, doc)
    sign_in(client, user, org)
    page = client.get(f"/documents/{doc.id}/").content.decode()
    assert "once the 1 number taken from it is removed" in page
    assert "Withdraw this upload" not in page


def test_numbers_on_an_older_version_count_too(two_orgs):
    org, _, user, _ = two_orgs
    v1 = add(org, user)
    number_from(org, user, v1)
    v2 = add(org, user, content=PDF + b"2", replaces=v1)
    with pytest.raises(documents.Rejected, match="still recorded"):
        withdraw(org, user, v2)
    with pytest.raises(documents.Rejected, match="Only the latest version"):
        withdraw(org, user, v1)


def test_a_reason_is_needed_and_it_happens_once(two_orgs):
    org, _, user, _ = two_orgs
    doc = add(org, user)
    with pytest.raises(documents.Rejected, match="Say why"):
        withdraw(org, user, doc, "   ")
    withdraw(org, user, doc)
    with pytest.raises(documents.Rejected, match="already been withdrawn"):
        withdraw(org, user, doc)


def test_nothing_new_can_be_taken_from_it(client, two_orgs):
    org, _, user, _ = two_orgs
    add_process(org)
    doc = add(org, user)
    withdraw(org, user, doc)
    sign_in(client, user, org)
    for action in ("entries", "figures", "carbon", "read", "replace"):
        assert client.post(f"/documents/{doc.id}/{action}/").status_code == 404, action
    with tenant(org.id):
        assert not ActivityRecord.objects.exists()


def test_the_same_file_can_come_back_only_as_another_kind(two_orgs):
    org, _, user, _ = two_orgs
    doc = add(org, user, kind=BILL)
    with pytest.raises(documents.Rejected, match="already here"):
        add(org, user, kind=FUEL)
    withdraw(org, user, doc, "it is a fuel invoice")
    with pytest.raises(documents.Rejected, match="withdrawn as electricity bill"):
        add(org, user, kind=BILL)
    assert add(org, user, kind=FUEL).sha256 == doc.sha256
    with pytest.raises(documents.Rejected, match="already here"):
        add(org, user, kind=EVIDENCE)


def test_a_waiting_reading_is_stopped(two_orgs):
    org, _, user, _ = two_orgs
    doc = add(org, user)
    with tenant(org.id):
        Reading.objects.create(organisation=org, document=doc, asked_by=user)
    withdraw(org, user, doc)
    with tenant(org.id):
        assert Reading.objects.get().status == Reading.Status.FAILED


def test_checks_and_new_binders_leave_it_out(two_orgs):
    org, _, user, _ = two_orgs
    add_process(org)
    bill = add(org, user)
    stamp = add(org, user, "stamp.png", PNG, EVIDENCE)
    withdraw(org, user, bill)
    withdraw(org, user, stamp, "not ours")
    with tenant(org.id):
        assert not any(f.documents for f in checks.run(2026))
        assert binder_documents([], None) == []


def test_a_number_added_in_the_same_moment_must_be_fixed(two_orgs):
    org, _, user, _ = two_orgs
    doc = add(org, user)
    withdraw(org, user, doc)
    number_from(org, user, doc)  # what a race with withdraw() would leave
    with tenant(org.id):
        (found,) = [
            f for f in checks.run(2026) if f.title == "Numbers from a file that was withdrawn"
        ]
    assert found.must_fix and len(found.entries) == 1


@pytest.mark.parametrize("role", ["viewer", "verifier"])
def test_read_only_people_cant_withdraw(client, two_orgs, role):
    org, _, user, _ = two_orgs
    doc = add(org, user)
    set_role(user, role)
    sign_in(client, user, org)
    assert client.post(f"/documents/{doc.id}/withdraw/", {"reason": "x"}).status_code == 403
    assert "Withdraw this upload" not in client.get(f"/documents/{doc.id}/").content.decode()


def test_another_company_cant_withdraw_or_see_it(client, two_orgs):
    a, b, ua, ub = two_orgs
    doc = add(a, ua)
    withdraw(a, ua, doc)
    sign_in(client, ub, b)
    assert client.post(f"/documents/{doc.id}/withdraw/", {"reason": "x"}).status_code == 404
    with tenant(b.id):
        assert not Withdrawal.objects.exists()
    assert Withdrawal.objects.count() == 0  # no tenant: fail closed


def test_a_withdrawal_is_never_changed_or_deleted(two_orgs):
    org, _, user, _ = two_orgs
    row = withdraw(org, user, add(org, user))
    with tenant(org.id):
        for sql in ("UPDATE capture_withdrawal SET reason = 'x'", "DELETE FROM capture_withdrawal"):
            with pytest.raises(ProgrammingError, match="never changed"), transaction.atomic():
                connection.cursor().execute(sql)
        assert Withdrawal.objects.get().reason == row.reason


def test_the_upload_itself_is_still_refused_when_wrong(two_orgs):
    org, _, user, _ = two_orgs
    with tenant(org.id), pytest.raises(documents.Rejected, match="PDF, JPEG or PNG"):
        documents.add(org, user, upload(content=b"nope"), BILL)
