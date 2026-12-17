import hashlib
from pathlib import Path

import pytest
from django.db import connection, transaction
from django.db.utils import DatabaseError, ProgrammingError
from samples import BILL, JPEG, PDF, PDF_2_PAGES, PNG, add, set_role, sign_in, upload

from capture import documents
from capture.models import SourceDocument
from core.models import AuditEvent
from core.tenancy import tenant

pytestmark = pytest.mark.django_db


def stored_files(media: Path):
    return [p for p in media.rglob("*") if p.is_file()]


# --- tenant isolation -------------------------------------------------------


def test_tenant_sees_only_its_documents(two_orgs):
    a, b, ua, ub = two_orgs
    doc = add(a, ua)
    add(b, ub, "b.pdf", PDF + b"b")
    with tenant(a.id):
        assert list(SourceDocument.objects.all()) == [doc]
    assert SourceDocument.objects.count() == 0  # no tenant set: fail closed
    with connection.cursor() as c:
        c.execute("SELECT count(*) FROM capture_sourcedocument")
        assert c.fetchone()[0] == 0


def test_cannot_write_a_document_into_another_tenant(two_orgs, media):
    a, b, ua, _ = two_orgs
    with (
        tenant(a.id),
        pytest.raises(ProgrammingError, match="row-level security"),
        transaction.atomic(),
    ):
        documents.add(b, ua, upload(), BILL)
    assert stored_files(media) == []  # a failed insert leaves no orphan file


def test_other_tenants_documents_are_not_found(client, two_orgs):
    a, b, ua, ub = two_orgs
    doc = add(a, ua, "secret-bill.pdf")
    sign_in(client, ub, b)
    assert b"secret-bill" not in client.get("/documents/").content
    assert client.get(f"/documents/{doc.id}/").status_code == 404
    assert client.get(f"/documents/{doc.id}/file/").status_code == 404
    assert client.get(f"/documents/{doc.id}/pages/1/").status_code == 404
    r = client.post(f"/documents/{doc.id}/replace/", {"file": upload(content=PDF + b"2")})
    assert r.status_code == 404


def test_same_file_in_two_tenants_is_allowed(two_orgs):
    a, b, ua, ub = two_orgs
    assert add(a, ua).sha256 == add(b, ub).sha256


# --- uploading --------------------------------------------------------------


def test_upload_stores_file_hash_and_audit_event(client, two_orgs, media):
    a, _, ua, _ = two_orgs
    sign_in(client, ua, a)
    r = client.post("/documents/add/", {"kind": BILL, "files": [upload()]}, follow=True)
    assert b"1 document added" in r.content and b"march.pdf" in r.content
    with tenant(a.id):
        doc = SourceDocument.objects.get()
        event = AuditEvent.objects.get(action="document.add")
    assert doc.sha256 == hashlib.sha256(PDF).hexdigest()
    assert (doc.kind, doc.version, doc.uploaded_by, doc.size) == (BILL, 1, ua, len(PDF))
    assert doc.content_type == "application/pdf"
    assert [p.read_bytes() for p in stored_files(media)] == [PDF]
    assert event.actor == ua and event.target == "march.pdf"
    assert event.details["document"] == str(doc.id) and event.details["sha256"] == doc.sha256


def test_one_bad_file_does_not_block_the_others(client, two_orgs):
    a, _, ua, _ = two_orgs
    sign_in(client, ua, a)
    files = [upload("mar.pdf"), upload("apr.xlsx", b"PK\x03\x04sheet"), upload("may.png", PNG)]
    r = client.post("/documents/add/", {"kind": BILL, "files": files}, follow=True)
    assert b"2 documents added" in r.content
    assert b"apr.xlsx wasn&#x27;t added" in r.content
    with tenant(a.id):
        assert set(SourceDocument.objects.values_list("original_name", flat=True)) == {
            "mar.pdf",
            "may.png",
        }


@pytest.mark.parametrize(
    ("content", "expected"),
    [(PDF, "application/pdf"), (PNG, "image/png"), (JPEG, "image/jpeg")],
)
def test_type_comes_from_content_not_name(two_orgs, content, expected):
    a, _, ua, _ = two_orgs
    doc = add(a, ua, "bill.html", content)
    assert doc.content_type == expected
    assert not doc.file.name.endswith(".html")


@pytest.mark.parametrize("content", [b"", b"<html><script>alert(1)</script>", b"PK\x03\x04"])
def test_other_file_types_are_refused(two_orgs, media, content):
    a, _, ua, _ = two_orgs
    with pytest.raises(documents.Rejected, match="PDF, JPEG or PNG"):
        add(a, ua, "bill.pdf", content)
    assert stored_files(media) == []


def test_oversized_file_is_refused(two_orgs, monkeypatch):
    a, _, ua, _ = two_orgs
    monkeypatch.setattr(documents, "MAX_BYTES", 10)
    with pytest.raises(documents.Rejected, match="larger than"):
        add(a, ua)


def test_same_file_twice_is_refused_so_a_bill_is_not_counted_twice(two_orgs, media):
    a, _, ua, _ = two_orgs
    add(a, ua, "march.pdf")
    with pytest.raises(documents.Rejected, match="already here as march.pdf"):
        add(a, ua, "march (1).pdf")
    assert len(stored_files(media)) == 1


@pytest.mark.parametrize("data", [{"kind": "nonsense"}, {}])
def test_missing_or_unknown_kind_is_refused(client, two_orgs, data):
    a, _, ua, _ = two_orgs
    sign_in(client, ua, a)
    r = client.post("/documents/add/", {**data, "files": [upload()]}, follow=True)
    assert b"Choose what kind of document" in r.content
    with tenant(a.id):
        assert not SourceDocument.objects.exists()


def test_no_file_chosen(client, two_orgs):
    a, _, ua, _ = two_orgs
    sign_in(client, ua, a)
    assert (
        b"Choose at least one file"
        in client.post("/documents/add/", {"kind": BILL}, follow=True).content
    )
    doc = add(a, ua)
    assert b"Choose a file" in client.post(f"/documents/{doc.id}/replace/", follow=True).content


@pytest.mark.parametrize("kind", ["broken", "locked"])
def test_pdf_that_will_not_open_is_refused(two_orgs, media, kind, monkeypatch):
    a, _, ua, _ = two_orgs
    if kind == "locked":  # PDFium's own error for a password-protected file
        import pypdfium2

        def locked(*args, **kw):
            raise pypdfium2.PdfiumError("password", err_code=pypdfium2.raw.FPDF_ERR_PASSWORD)

        monkeypatch.setattr("capture.pdf.pdfium.PdfDocument", locked)
    expected = {"broken": "can't be opened", "locked": "password"}[kind]
    with pytest.raises(documents.Rejected, match=expected):
        add(a, ua, content=b"%PDF-1.7\nnot really" if kind == "broken" else PDF)
    assert stored_files(media) == []


# --- versions ---------------------------------------------------------------


def test_replacing_keeps_the_old_version(client, two_orgs, media):
    a, _, ua, _ = two_orgs
    v1 = add(a, ua, "march.pdf")
    sign_in(client, ua, a)
    r = client.post(
        f"/documents/{v1.id}/replace/", {"file": upload("fixed.pdf", PDF + b"!")}, follow=True
    )
    assert r.status_code == 200 and b"fixed.pdf" in r.content
    with tenant(a.id):
        v2 = SourceDocument.objects.get(version=2)
        assert v2.replaces == v1 and v2.kind == v1.kind
        assert v1.versions() == v2.versions() == [v2, v1]
        assert AuditEvent.objects.get(action="document.replace").details["replaces"] == str(v1.id)
    assert len(stored_files(media)) == 2
    listing = client.get("/documents/").content
    assert b"fixed.pdf" in listing and b"march.pdf" not in listing
    assert b"".join(client.get(f"/documents/{v1.id}/file/").streaming_content) == PDF
    assert b"has been replaced" in client.get(f"/documents/{v1.id}/").content


def test_only_the_latest_version_can_be_replaced(two_orgs, media):
    a, _, ua, _ = two_orgs
    v1 = add(a, ua)
    add(a, ua, content=PDF + b"2", replaces=v1)
    with pytest.raises(documents.Rejected, match="already been replaced"):
        add(a, ua, content=PDF + b"3", replaces=v1)
    assert len(stored_files(media)) == 2


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE capture_sourcedocument SET sha256 = 'x'",
        "DELETE FROM capture_sourcedocument",
        "TRUNCATE capture_sourcedocument CASCADE",
    ],
)
def test_documents_cannot_be_changed_or_deleted(two_orgs, sql):
    a, _, ua, _ = two_orgs
    add(a, ua)
    with (
        tenant(a.id),
        pytest.raises(DatabaseError, match="never changed"),
        transaction.atomic(),
        connection.cursor() as c,
    ):
        c.execute("SET CONSTRAINTS ALL IMMEDIATE")
        c.execute(sql)


# --- viewing ----------------------------------------------------------------


def test_file_is_served_safely(client, two_orgs):
    a, _, ua, _ = two_orgs
    doc = add(a, ua, "bill.html", PDF)
    sign_in(client, ua, a)
    r = client.get(f"/documents/{doc.id}/file/")
    assert b"".join(r.streaming_content) == PDF
    assert r["Content-Type"] == "application/pdf"
    assert r["X-Content-Type-Options"] == "nosniff"
    assert r["X-Frame-Options"] == "DENY"
    assert "no-store" in r["Cache-Control"] and "private" in r["Cache-Control"]


@pytest.mark.parametrize(
    "path",
    [
        "/documents/",
        "/documents/{id}/",
        "/documents/{id}/file/",
        "/documents/{id}/pages/1/",
        "/data/",
        "/data/2026/10/",
        "/plant/",
    ],
)
def test_login_and_company_are_required(client, two_orgs, path):
    a, _, ua, _ = two_orgs
    path = path.format(id=add(a, ua).id)
    assert client.get(path).url.startswith("/login/")
    client.force_login(ua)  # signed in, no company chosen
    assert client.get(path).url == "/"


def test_pdf_pages_are_shown_as_images(client, two_orgs):
    a, _, ua, _ = two_orgs
    doc = add(a, ua, content=PDF_2_PAGES)
    photo = add(a, ua, "photo.png", PNG)
    assert (doc.pages, photo.pages) == (2, 1)
    sign_in(client, ua, a)
    html = client.get(f"/documents/{doc.id}/").content.decode()
    assert f"/documents/{doc.id}/pages/2/" in html and "/pages/3/" not in html
    r = client.get(f"/documents/{doc.id}/pages/2/")
    assert r["Content-Type"] == "image/webp" and r.content[8:12] == b"WEBP"
    assert "no-store" in r["Cache-Control"]
    for path in (f"{doc.id}/pages/0", f"{doc.id}/pages/3", f"{photo.id}/pages/1"):
        assert client.get(f"/documents/{path}/").status_code == 404


# --- roles ------------------------------------------------------------------


@pytest.mark.parametrize("role", ["owner", "editor", "consultant"])
def test_editing_roles_can_upload(client, two_orgs, role):
    a, _, ua, _ = two_orgs
    set_role(ua, role)
    sign_in(client, ua, a)
    assert b'type="file"' in client.get("/documents/").content
    client.post("/documents/add/", {"kind": BILL, "files": [upload()]})
    with tenant(a.id):
        assert SourceDocument.objects.count() == 1


@pytest.mark.parametrize("role", ["viewer", "verifier"])
def test_read_only_roles_can_look_but_not_upload(client, two_orgs, role):
    a, _, ua, _ = two_orgs
    doc = add(a, ua)
    set_role(ua, role)
    sign_in(client, ua, a)
    for page in ("/documents/", f"/documents/{doc.id}/"):
        r = client.get(page)
        assert r.status_code == 200 and b'type="file"' not in r.content
    assert client.get(f"/documents/{doc.id}/file/").status_code == 200
    other = {"kind": BILL, "files": [upload(content=PDF + b"2")]}
    assert client.post("/documents/add/", other).status_code == 403
    r = client.post(f"/documents/{doc.id}/replace/", {"file": upload(content=PDF + b"2")})
    assert r.status_code == 403 and b"read-only" in r.content
    with tenant(a.id):
        assert SourceDocument.objects.count() == 1
