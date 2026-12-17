"""Taking in uploaded files. The bytes are stored as received and never overwritten."""

import hashlib
import uuid

from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction

from core import audit

from . import pdf, reading
from .models import SourceDocument

MAX_BYTES = 20 * 1024 * 1024
EXTENSIONS = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png"}


class Rejected(Exception):
    """The file can't be taken in. The message is written for the user."""


def _content_type(head: bytes) -> str | None:
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if b"%PDF-" in head:  # some scanners write a few bytes before the PDF header
        return "application/pdf"
    return None


def add(org, user, upload, kind, replaces=None) -> SourceDocument:
    """Store an upload as a new document, or as the next version of `replaces`, and have the
    worker read it if it is a bill.
    The caller must already be scoped to `org` (see core.tenancy)."""
    name = upload.name[:255]
    if upload.size > MAX_BYTES:
        raise Rejected(
            f"{name} wasn't added: it is larger than {MAX_BYTES // 1024**2} MB. "
            "Scan it at a lower quality or split it."
        )
    content_type = _content_type(upload.read(1024))
    if content_type is None:
        raise Rejected(f"{name} wasn't added. Use a PDF, JPEG or PNG file.")

    upload.seek(0)
    digest = hashlib.sha256()
    for chunk in upload.chunks():
        digest.update(chunk)
    sha256 = digest.hexdigest()

    same = SourceDocument.objects.filter(sha256=sha256).first()
    if same:
        raise Rejected(f"{name} wasn't added: the same file is already here as {same}.")
    if replaces and SourceDocument.objects.filter(replaces=replaces).exists():
        raise Rejected(f"{replaces} has already been replaced. Open its latest version instead.")

    pages = 1
    if content_type == "application/pdf":
        upload.seek(0)
        try:
            pages = pdf.page_count(upload.read())
        except pdf.CannotOpen as e:
            raise Rejected(f"{name} wasn't added: {e}") from e

    doc_id = uuid.uuid4()
    # The path uses only values we generate, never the user's file name.
    path = default_storage.save(f"{org.id}/{doc_id}{EXTENSIONS[content_type]}", upload)
    try:
        with transaction.atomic():
            doc = SourceDocument.objects.create(
                id=doc_id,
                organisation=org,
                kind=kind,
                file=path,
                original_name=name,
                content_type=content_type,
                size=upload.size,
                pages=pages,
                sha256=sha256,
                version=replaces.version + 1 if replaces else 1,
                replaces=replaces,
                uploaded_by=user,
            )
            details = {"document": str(doc.id), "kind": kind, "sha256": sha256}
            if replaces:
                details["replaces"] = str(replaces.id)
            audit.record(
                org,
                user,
                "document.replace" if replaces else "document.add",
                target=name[:200],
                **details,
            )
    except Exception as e:
        default_storage.delete(path)
        if isinstance(e, IntegrityError):  # lost a race with another upload
            raise Rejected(
                f"{name} wasn't added: someone else just added or replaced it. Reload the page."
            ) from e
        raise
    reading.start(org, user, doc)
    return doc
