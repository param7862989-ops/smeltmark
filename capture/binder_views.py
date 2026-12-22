"""The evidence binder, which is made and listed on the report page."""

import tempfile

from django.contrib import messages
from django.http import FileResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET, require_POST

from core.access import edit_required, org_required
from core.words import say, t

from . import binder as work
from .emission_views import _valid
from .models import EvidenceBinder


def _back(year):
    return redirect(reverse("reports_year", args=[year]) + "#binder")


@edit_required
@require_POST
def binder_make(request, year):
    year = _valid(year)
    try:
        binder, new = work.make(request.org, request.user, year)
    except work.NotReady:
        for problem in work.missing(request.org, year).values():
            messages.error(request, t(problem))
        return redirect("reports_year", year)
    if new:
        messages.success(request, t(say("%(binder)s made.", binder=binder)))
    else:
        messages.success(
            request,
            t(say("Nothing has changed since binder version %(version)s.", version=binder.version)),
        )
    return _back(year)


def _name(binder, what, ending):
    draft = ", draft" if binder.draft else ""
    return f"{what} {binder.year} v{binder.version}{draft}.{ending}"


@org_required
@require_GET
@cache_control(private=True, no_store=True)
def binder_index(request, binder_id):
    return index_pdf(
        get_object_or_404(EvidenceBinder.objects.select_related("report"), pk=binder_id)
    )


def index_pdf(binder):
    name = _name(binder, "Evidence index", "pdf")
    return FileResponse(binder.file.open("rb"), content_type="application/pdf", filename=name)


@org_required
@require_GET
@cache_control(private=True, no_store=True)
def binder_file(request, binder_id):
    rows = EvidenceBinder.objects.select_related("report__run", "plan")
    binder = get_object_or_404(rows, pk=binder_id)
    try:
        return binder_zip(binder)
    except work.Damaged as e:
        messages.error(request, t(say("The binder can't be downloaded. %(reason)s", reason=e)))
        return _back(binder.year)


def binder_zip(binder):
    # On disk, because a year of scans is too big for memory. The response closes it.
    out = tempfile.TemporaryFile()  # noqa: SIM115
    try:
        work.pack(binder, out)
    except BaseException:
        out.close()
        raise
    out.seek(0)
    name = _name(binder, "Evidence binder", "zip")
    return FileResponse(out, as_attachment=True, filename=name, content_type="application/zip")
