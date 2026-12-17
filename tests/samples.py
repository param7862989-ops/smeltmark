"""Sample files and shortcuts shared by the tests."""

from django.core.files.uploadedfile import SimpleUploadedFile

from capture import documents
from capture.models import Installation, Process, SourceDocument
from core.models import Membership
from core.tenancy import tenant

PDF = (  # the smallest file a PDF reader accepts: one blank A4 page
    b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]>>endobj\n"
    b"trailer<</Root 1 0 R>>\n"
)
PDF_2_PAGES = PDF.replace(b"/Kids[3 0 R]/Count 1", b"/Kids[3 0 R 3 0 R]/Count 2")
PNG = b"\x89PNG\r\n\x1a\npixels"
JPEG = b"\xff\xd8\xff\xe0pixels"
BILL = SourceDocument.Kind.ELECTRICITY_BILL


def upload(name="march.pdf", content=PDF):
    return SimpleUploadedFile(name, content, content_type="application/x-client-says-anything")


def add(org, user, name="march.pdf", content=PDF, kind=BILL, **kw):
    with tenant(org.id):
        return documents.add(org, user, upload(name, content), kind, **kw)


def add_process(org, name="Melting", route="induction_furnace"):
    with tenant(org.id):
        plant = Installation.objects.get_or_create(
            organisation=org, defaults={"name": "Unit 1", "address": "Bhavnagar"}
        )[0]
        return Process.objects.create(
            organisation=org, installation=plant, name=name, route=route, cn_codes=["72071114"]
        )


def sign_in(client, user, org):
    client.force_login(user)
    session = client.session
    session["org_id"] = str(org.id)
    session.save()


def set_role(user, role):
    Membership.objects.filter(user=user).update(role=role)
