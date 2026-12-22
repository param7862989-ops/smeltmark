from django.contrib import messages
from django.db.models import Count
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET, require_POST

from core.access import edit_required, org_required
from core.words import say, t

from . import documents, pdf, reading
from .forms import EntryForm
from .lab_views import LAB_REPORT, render_lab_report
from .models import ActivityRecord, Process, Reading, SourceDocument, Withdrawal
from .supplier_views import REPORT, render_report

DEFAULT_ITEM = {
    SourceDocument.Kind.ELECTRICITY_BILL: "electricity",
    SourceDocument.Kind.PRODUCTION_LOG: "output",
}
EVIDENCE = SourceDocument.Kind.EVIDENCE

# Every lookup below goes through row-level security, so another company's id is a 404.


@org_required
@require_GET
def document_list(request):
    current = (
        SourceDocument.objects.filter(replaced_by=None, withdrawal=None)
        .select_related("uploaded_by")
        .annotate(
            entry_count=Count("entries", distinct=True)
            + Count("figures", distinct=True)
            + Count("carbon_readings", distinct=True),
            reading=reading.latest_status(),
        )
    )
    return render(
        request,
        "capture/documents.html",
        {
            "documents": current,
            "withdrawn": Withdrawal.objects.select_related("document", "withdrawn_by").order_by(
                "-withdrawn_at"
            ),
            "kinds": SourceDocument.Kind.choices,
            "chosen": request.GET.get("kind"),
        },
    )


@edit_required
@require_POST
def document_add(request):
    kind, files = request.POST.get("kind"), request.FILES.getlist("files")
    if kind not in SourceDocument.Kind:
        messages.error(request, t(say("Choose what kind of document you're adding.")))
    elif not files:
        messages.error(request, t(say("Choose at least one file.")))
    else:
        added = 0
        for f in files:
            try:
                documents.add(request.org, request.user, f, kind)
                added += 1
            except documents.Rejected as e:
                messages.error(request, t(str(e)))
        if added:
            messages.success(
                request,
                t(
                    say("1 document added.")
                    if added == 1
                    else say("%(n)s documents added.", n=added)
                ),
            )
    return redirect("documents")


@org_required
@require_GET
def document_detail(request, doc_id):
    doc = get_object_or_404(SourceDocument.objects.select_related("uploaded_by"), pk=doc_id)
    pages = {REPORT: render_report, LAB_REPORT: render_lab_report, EVIDENCE: render_evidence}
    return pages.get(doc.kind, render_document)(request, doc)


def render_document(request, doc, form=None):
    """The document beside the numbers taken from it. Pass a `form` to show its errors."""
    versions = doc.versions()
    latest = versions[0]
    entries = ActivityRecord.objects.filter(document__in=versions).select_related(
        "process", "document", "confirmed_by", "good", "made_in"
    )
    has_process = Process.objects.exists()
    attempt, to_check, current = None, [], None
    if request.can_edit and has_process and doc == latest and not latest.withdrawn:
        attempt = reading.latest(doc)
        done = {e.item for e in entries}
        to_check = [s for s in reading.found(doc) if not any(s.covers(i) for i in done)]
        item = form.data.get("item") if form else request.GET.get("item")
        current = next((s for s in to_check if item and s.covers(item)), None)
        if form is None:
            current = current or next(iter(to_check), None)
            form = _entry_form(doc, versions, entries, current)
    return render(
        request,
        "capture/document.html",
        {
            "doc": doc,
            "versions": versions,
            "latest": latest,
            "entries": entries,
            "has_process": has_process,
            "form": form,
            "attempt": attempt,
            "can_read": reading.can_read(doc),
            "to_check": to_check,
            "current": current,
            "pages_read": reading.MAX_PAGES,
        },
    )


def render_evidence(request, doc):
    """Nothing is taken from it; it only goes into the evidence binder."""
    versions = doc.versions()
    context = {"doc": doc, "versions": versions, "latest": versions[0]}
    return render(request, "capture/evidence.html", context)


def _entry_form(doc, versions, entries, suggestion):
    """An unsent form, filled in as far as the document or the last entry from it allows."""
    initial = {}
    # A log often holds several numbers for the same month and process.
    last = entries.order_by("-confirmed_at").first()
    if last:
        initial = {"month": last.month, "process": last.process}
    elif not suggestion:
        initial = {"item": DEFAULT_ITEM.get(doc.kind)}
    suggested = suggestion.initial() if suggestion else {}
    form = EntryForm(versions=versions, initial=initial | suggested)
    for name in suggested:
        form.fields[name].widget.attrs["class"] = "chalk"
    return form


@edit_required
@require_POST
def document_read(request, doc_id):
    doc = get_object_or_404(SourceDocument, pk=doc_id, withdrawal=None)
    if reading.found(doc):
        messages.error(request, t(say("This document has already been read.")))
    else:
        reading.start(request.org, request.user, doc)
    return redirect("document", doc.id)


@org_required
@require_GET
def document_reading(request, doc_id):
    """Asked by the document page every few seconds while it waits for the reading."""
    attempt = reading.latest(get_object_or_404(SourceDocument, pk=doc_id))
    return JsonResponse({"waiting": bool(attempt and attempt.status == Reading.Status.WAITING)})


@edit_required
@require_POST
def document_replace(request, doc_id):
    old = get_object_or_404(SourceDocument, pk=doc_id, withdrawal=None)
    upload = request.FILES.get("file")
    if not upload:
        messages.error(request, t(say("Choose a file.")))
        return redirect("document", old.id)
    try:
        new = documents.add(request.org, request.user, upload, old.kind, replaces=old)
    except documents.Rejected as e:
        messages.error(request, t(str(e)))
        return redirect("document", old.id)
    messages.success(
        request,
        t(
            say(
                "Version %(version)s added. Version %(before)s is kept.",
                version=new.version,
                before=old.version,
            )
        ),
    )
    return redirect("document", new.id)


@edit_required
@require_POST
def document_withdraw(request, doc_id):
    doc = get_object_or_404(SourceDocument, pk=doc_id)
    try:
        documents.withdraw(request.org, request.user, doc, request.POST.get("reason", ""))
    except documents.Rejected as e:
        messages.error(request, t(str(e)))
        return redirect("document", doc.id)
    messages.success(
        request, t(say("%(doc)s was withdrawn. It is kept, at the end of this list.", doc=doc))
    )
    return redirect("documents")


@org_required
@require_GET
@cache_control(private=True, no_store=True)
def document_file(request, doc_id):
    doc = get_object_or_404(SourceDocument, pk=doc_id)
    return FileResponse(
        doc.file.open("rb"), content_type=doc.content_type, filename=doc.original_name
    )


@org_required
@require_GET
@cache_control(private=True, no_store=True)
def document_page(request, doc_id, number):
    """One page of a PDF as an image, because phones can't show a PDF inside a page."""
    doc = get_object_or_404(SourceDocument, pk=doc_id, content_type="application/pdf")
    if number not in doc.page_numbers:
        raise Http404
    with doc.file.open("rb") as f:
        return HttpResponse(pdf.page_image(f.read(), number), content_type="image/webp")
