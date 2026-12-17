from django.contrib import messages
from django.http import FileResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import cache_control
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET, require_POST

from core.access import edit_required, org_required

from . import documents
from .models import SourceDocument

# Every lookup below goes through row-level security, so another company's id is a 404.


@org_required
@require_GET
def document_list(request):
    current = SourceDocument.objects.filter(replaced_by=None).select_related("uploaded_by")
    return render(
        request,
        "capture/documents.html",
        {"documents": current, "kinds": SourceDocument.Kind.choices},
    )


@edit_required
@require_POST
def document_add(request):
    kind, files = request.POST.get("kind"), request.FILES.getlist("files")
    if kind not in SourceDocument.Kind:
        messages.error(request, "Choose what kind of document you're adding.")
    elif not files:
        messages.error(request, "Choose at least one file.")
    else:
        added = 0
        for f in files:
            try:
                documents.add(request.org, request.user, f, kind)
                added += 1
            except documents.Rejected as e:
                messages.error(request, str(e))
        if added:
            messages.success(request, f"{added} document{'' if added == 1 else 's'} added.")
    return redirect("documents")


@org_required
@require_GET
def document_detail(request, doc_id):
    doc = get_object_or_404(SourceDocument.objects.select_related("uploaded_by"), pk=doc_id)
    versions = doc.versions()
    return render(
        request,
        "capture/document.html",
        {"doc": doc, "versions": versions, "latest": versions[0]},
    )


@edit_required
@require_POST
def document_replace(request, doc_id):
    old = get_object_or_404(SourceDocument, pk=doc_id)
    upload = request.FILES.get("file")
    if not upload:
        messages.error(request, "Choose a file.")
        return redirect("document", old.id)
    try:
        new = documents.add(request.org, request.user, upload, old.kind, replaces=old)
    except documents.Rejected as e:
        messages.error(request, str(e))
        return redirect("document", old.id)
    messages.success(request, f"Version {new.version} added. Version {old.version} is kept.")
    return redirect("document", new.id)


@org_required
@require_GET
@xframe_options_sameorigin  # the document page shows PDFs in a frame
@cache_control(private=True, no_store=True)
def document_file(request, doc_id):
    doc = get_object_or_404(SourceDocument, pk=doc_id)
    return FileResponse(
        doc.file.open("rb"), content_type=doc.content_type, filename=doc.original_name
    )
