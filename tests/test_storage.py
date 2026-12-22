"""Files in Amazon S3, imitated by moto: no account and no network."""

import hashlib

import boto3
import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from moto import mock_aws
from samples import PDF, PNG, add, sign_in
from test_binder import filled, outputs
from test_emissions import plant, today
from test_shares import come_in, share, visitor

from capture import binder
from capture.models import EmissionsReport, EvidenceBinder
from core.tenancy import tenant

pytestmark = pytest.mark.django_db
__all__ = ["filled", "plant", "today", "visitor"]  # fixtures

BUCKET = "smeltmark-test"


@pytest.fixture
def s3(settings, monkeypatch):
    """Comes first among a test's fixtures, so everything the others store goes to S3."""
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    with mock_aws():
        client = boto3.client("s3", region_name="ap-south-1")
        client.create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-south-1"}
        )
        settings.STORAGES = {
            "default": {
                "BACKEND": "storages.backends.s3.S3Storage",
                "OPTIONS": {
                    "bucket_name": BUCKET,
                    "region_name": "ap-south-1",
                    "file_overwrite": False,
                    "default_acl": None,
                    "object_parameters": {"ServerSideEncryption": "AES256"},
                },
            },
            "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
        }
        yield client


def keys(s3):
    return sorted(o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", []))


def test_an_upload_goes_to_s3_encrypted_and_comes_back_through_the_app(s3, client, two_orgs, media):
    org, _, user, _ = two_orgs
    doc = add(org, user, "march.png", PNG)
    (key,) = keys(s3)
    assert key == f"{org.id}/{doc.id}.png" and list(media.iterdir()) == []
    assert s3.head_object(Bucket=BUCKET, Key=key)["ServerSideEncryption"] == "AES256"
    sign_in(client, user, org)
    answer = client.get(f"/documents/{doc.id}/file/")
    assert b"".join(answer.streaming_content) == PNG


def test_a_name_already_taken_never_overwrites(s3):
    first = default_storage.save("x/a.pdf", ContentFile(b"one"))
    second = default_storage.save("x/a.pdf", ContentFile(b"two"))
    assert first != second
    assert s3.get_object(Bucket=BUCKET, Key=first)["Body"].read() == b"one"


def test_pdf_pages_report_and_binder_work_from_s3(s3, client, visitor, filled):
    """The whole way through: a PDF's page image, the report, and the binder ZIP via a share link."""
    org, user, *_ = filled
    outputs(org, user)
    with tenant(org.id):
        binder.make(org, user, 2026)
        report = EmissionsReport.objects.get()
        made = EvidenceBinder.objects.get()
    stored = keys(s3)
    assert f"{org.id}/reports/{report.id}.pdf" in stored and len(stored) >= 4
    doc = add(org, user, "bill.pdf", PDF + b"%s3")
    sign_in(client, user, org)
    assert client.get(f"/documents/{doc.id}/pages/1/")["Content-Type"] == "image/webp"
    _, url = share(client, org, user, "binder")
    come_in(visitor, url)
    data = b"".join(visitor.get(url + "binder/").streaming_content)
    index = b"".join(visitor.get(url + "index/").streaming_content)
    assert data[:2] == b"PK" and hashlib.sha256(index).hexdigest() == made.sha256
