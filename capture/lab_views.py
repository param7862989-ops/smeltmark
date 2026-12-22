"""Carbon contents from a laboratory's report."""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from core.access import edit_required
from core.words import say, t

from .forms import CarbonForm
from .models import CarbonReading, Process, SourceDocument
from .supplier_views import remove_row, save_form

LAB_REPORT = SourceDocument.Kind.LAB_REPORT


def render_lab_report(request, doc, form=None):
    """A laboratory's report beside the readings taken from it."""
    versions = doc.versions()
    has_process = any(p.carbon_items for p in Process.objects.all())
    if form is None and request.can_edit and has_process and doc == versions[0]:
        form = CarbonForm(versions=versions, initial=_shared(versions))
    return render(
        request,
        "capture/lab.html",
        {
            "doc": doc,
            "versions": versions,
            "latest": versions[0],
            "readings": CarbonReading.objects.filter(document__in=versions).select_related(
                "process", "document", "confirmed_by"
            ),
            "has_process": has_process,
            "form": form,
        },
    )


def _shared(versions) -> dict:
    """What the samples on one report usually have in common."""
    last = CarbonReading.objects.filter(document__in=versions).order_by("-confirmed_at").first()
    names = ("first", "last", "lab", "lab_type", "accreditation", "reason", "method")
    return {"material": last.material} | {n: getattr(last, n) for n in names} if last else {}


@edit_required
@require_POST
def carbon_add(request, doc_id):
    doc = get_object_or_404(SourceDocument, pk=doc_id, kind=LAB_REPORT, withdrawal=None)
    versions = doc.versions()
    if doc != versions[0]:
        messages.error(
            request, t(say("This file was replaced. Enter the readings from this version."))
        )
        return redirect("document", versions[0].id)
    form = CarbonForm(request.POST, versions=versions)
    if form.is_valid() and save_form(
        request, form, "carbon", form.DUPLICATE, document=doc, confirmed_by=request.user
    ):
        return redirect("document", doc.id)
    return render_lab_report(request, doc, form)


@edit_required
@require_http_methods(["GET", "POST"])
def carbon_edit(request, reading_id):
    reading = get_object_or_404(
        CarbonReading.objects.select_related("process", "document"), pk=reading_id
    )
    title, before, versions = str(reading), reading.facts(), reading.document.versions()
    form = CarbonForm(request.POST or None, instance=reading, versions=versions)
    if (
        request.method == "POST"
        and form.is_valid()
        and save_form(
            request,
            form,
            "carbon",
            form.DUPLICATE,
            before,
            document=versions[0],  # confirming again is against the newest version
            confirmed_by=request.user,
        )
    ):
        return redirect("document", versions[0].id)
    return render(
        request,
        "capture/carbon.html",
        {"form": form, "title": title, "reading_id": reading_id, "doc": versions[0]},
    )


@edit_required
@require_POST
def carbon_remove(request, reading_id):
    reading = get_object_or_404(
        CarbonReading.objects.select_related("process", "document"), pk=reading_id
    )
    doc = reading.document.versions()[0]
    remove_row(request, reading, "carbon")
    return redirect("document", doc.id)
