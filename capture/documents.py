"""Taking in uploaded files. The bytes are stored as received and never overwritten."""

import hashlib
import uuid

from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction

from core import audit
from core.words import say

from . import pdf, reading
from .models import Reading, SourceDocument, Withdrawal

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
            say(
                "%(name)s wasn't added: it is larger than %(max_bytes)s MB. Scan it at a lower quality or split it.",
                name=name,
                max_bytes=MAX_BYTES // 1024**2,
            )
        )
    content_type = _content_type(upload.read(1024))
    if content_type is None:
        raise Rejected(say("%(name)s wasn't added. Use a PDF, JPEG or PNG file.", name=name))

    upload.seek(0)
    digest = hashlib.sha256()
    for chunk in upload.chunks():
        digest.update(chunk)
    sha256 = digest.hexdigest()

    same = SourceDocument.objects.filter(sha256=sha256, withdrawal=None).first()
    if same:
        raise Rejected(
            say(
                "%(name)s wasn't added: the same file is already here as %(same)s.",
                name=name,
                same=same,
            )
        )
    if SourceDocument.objects.filter(sha256=sha256, kind=kind).exists():
        label = say(SourceDocument.Kind(kind).label).lower()
        raise Rejected(
            say(
                "%(name)s wasn't added: it was withdrawn as %(label)s. It can only come back as another kind of document.",
                name=name,
                label=label,
            )
        )
    if replaces and SourceDocument.objects.filter(replaces=replaces).exists():
        raise Rejected(
            say(
                "%(replaces)s has already been replaced. Open its latest version instead.",
                replaces=replaces,
            )
        )

    pages = 1
    if content_type == "application/pdf":
        upload.seek(0)
        try:
            pages = pdf.page_count(upload.read())
        except pdf.CannotOpen as e:
            raise Rejected(say("%(name)s wasn't added: %(reason)s", name=name, reason=e)) from e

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
                say(
                    "%(name)s wasn't added: someone else just added or replaced it. Reload the page.",
                    name=name,
                )
            ) from e
        raise
    reading.start(org, user, doc)
    return doc


def withdraw(org, user, doc, reason) -> Withdrawal:
    """Mark an upload as a mistake. Nothing is deleted. Refused while a number taken from any of its
    versions is still recorded, so a figure never rests on a withdrawn file.
    The caller must already be scoped to `org`."""
    reason = " ".join(reason.split())[:300]
    if not reason:
        raise Rejected(say('Say why it is being withdrawn, such as "wrong month".'))
    with transaction.atomic():
        # Locks out a number being added from it until this is decided.
        versions = list(
            SourceDocument.objects.select_for_update().filter(pk__in=[v.pk for v in doc.versions()])
        )
        if SourceDocument.objects.filter(replaces=doc).exists():
            raise Rejected(say("Only the latest version can be withdrawn. Open it instead."))
        if Withdrawal.objects.filter(document=doc).exists():
            raise Rejected(say("%(doc)s has already been withdrawn.", doc=doc))
        doc.__dict__.pop("uses", None)
        if used := doc.uses:
            raise Rejected(
                say(
                    "%(doc)s wasn't withdrawn: 1 number taken from it is still recorded. Remove it "
                    "first.",
                    doc=doc,
                )
                if used == 1
                else say(
                    "%(doc)s wasn't withdrawn: %(used)s numbers taken from it are still recorded. "
                    "Remove them first.",
                    doc=doc,
                    used=used,
                )
            )
        row = Withdrawal.objects.create(
            organisation=org, document=doc, reason=reason, withdrawn_by=user
        )
        Reading.objects.filter(document__in=versions, status=Reading.Status.WAITING).update(
            status=Reading.Status.FAILED, problem="The document was withdrawn."
        )
        audit.record(
            org,
            user,
            "document.withdraw",
            target=str(doc)[:200],
            document=str(doc.id),
            reason=reason,
        )
    return row
