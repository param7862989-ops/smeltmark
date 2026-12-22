"""Entries: the confirmed numbers, one month at a time."""

from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.timezone import localdate
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from core import audit
from core.access import edit_required, org_required
from core.words import say, t

from . import reading
from .forms import FIRST_MONTH, EntryForm, months
from .models import ITEMS, ActivityRecord, Process, SourceDocument
from .supplier_views import REPORT
from .templatetags.capture_tags import amount
from .views import render_document


def _save(request, form, document, before=None, read=None) -> ActivityRecord | None:
    """Save a valid form as confirmed by this user. None if someone else got there first.
    `read` is what the AI had suggested, so the log shows what the person changed."""
    entry = form.save(commit=False)
    entry.organisation, entry.document, entry.confirmed_by = request.org, document, request.user
    try:
        with transaction.atomic():
            entry.save()
            details = {k: v for k, v in (("before", before), ("read", read)) if v}
            audit.record(
                request.org,
                request.user,
                "entry.edit" if before else "entry.add",
                target=str(entry),
                entry=str(entry.id),
                **details,
                after=entry.facts(),
            )
    except IntegrityError:
        form.add_error(None, form.duplicate_message(form.cleaned_data))
        return None
    messages.success(
        request,
        t(
            say(
                "Confirmed: %(quantity)s %(unit)s. %(entry)s.",
                quantity=amount(entry.quantity),
                unit=entry.unit,
                entry=entry,
            )
        ),
    )
    return entry


def _home_of(entry):
    """The page an entry belongs to: its document, or its month if it was entered by hand."""
    if entry.document_id:
        return redirect("document", entry.document.versions()[0].id)
    return redirect("month", entry.month.year, entry.month.month)


@edit_required
@require_POST
def entry_from_document(request, doc_id):
    doc = get_object_or_404(SourceDocument.objects.exclude(kind=REPORT), pk=doc_id, withdrawal=None)
    versions = doc.versions()
    if doc != versions[0]:
        messages.error(
            request, t(say("This file was replaced. Enter the number from this version."))
        )
        return redirect("document", versions[0].id)
    form = EntryForm(request.POST, versions=versions)
    if form.is_valid():
        item = form.cleaned_data["item"]
        read = next((s.facts() for s in reading.found(doc) if s.covers(item)), None)
        if _save(request, form, doc, read=read):
            return redirect("document", doc.id)
    return render_document(request, doc, form)


@edit_required
@require_http_methods(["GET", "POST"])
def entry_manual(request):
    if not Process.objects.exists():
        messages.error(request, t(say("Add a process before you enter numbers.")))
        return redirect("plant")
    form = EntryForm(request.POST or None, initial={"month": request.GET.get("month")})
    if request.method == "POST" and form.is_valid():
        entry = _save(request, form, document=None)
        if entry:
            return _home_of(entry)
    return render(request, "capture/entry.html", {"form": form})


@edit_required
@require_http_methods(["GET", "POST"])
def entry_edit(request, entry_id):
    entry = get_object_or_404(ActivityRecord.objects.select_related("document"), pk=entry_id)
    versions = entry.document.versions() if entry.document else []
    # Confirming again is always against the newest version of the file.
    doc = versions[0] if versions else None
    title, before = str(entry), entry.facts()
    form = EntryForm(request.POST or None, instance=entry, versions=versions)
    if request.method == "POST" and form.is_valid():
        saved = _save(request, form, doc, before)
        if saved:
            return _home_of(saved)
    return render(
        request,
        "capture/entry.html",
        {"form": form, "title": title, "entry_id": entry_id, "doc": doc},
    )


@edit_required
@require_POST
def entry_remove(request, entry_id):
    entry = get_object_or_404(ActivityRecord, pk=entry_id)
    page, before, name = _home_of(entry), entry.facts(), str(entry)
    with transaction.atomic():
        entry.delete()
        audit.record(
            request.org, request.user, "entry.remove", name, entry=str(entry_id), before=before
        )
    messages.success(
        request, t(say("Removed: %(name)s. The old value stays in the activity log.", name=name))
    )
    return page


@org_required
@require_GET
def year(request, year=None):
    """What has been recorded for each process, month by month, so gaps stand out."""
    this_year = localdate().year
    year = year or this_year
    if not FIRST_MONTH.year <= year <= this_year:
        raise Http404
    processes = list(Process.objects.all())
    rows = {p.id: {} for p in processes}  # process -> (item, unit) -> 12 sums
    for e in ActivityRecord.objects.filter(month__year=year):
        cells = rows[e.process_id].setdefault((e.item, e.unit), [None] * 12)
        cells[e.month.month - 1] = (cells[e.month.month - 1] or Decimal(0)) + e.quantity
    order = list(ITEMS)
    tables = [
        {
            "process": p,
            "rows": [
                {
                    "item": ITEMS[item],
                    "unit": unit,
                    "cells": cells,
                    "total": sum(c for c in cells if c is not None),
                }
                for (item, unit), cells in sorted(
                    rows[p.id].items(), key=lambda r: (order.index(r[0][0]), r[0][1])
                )
            ],
        }
        for p in processes
    ]
    reportable = months()
    return render(
        request,
        "capture/year.html",
        {
            "year": year,
            "years": range(FIRST_MONTH.year, this_year + 1),
            "tables": tables,
            "months": [
                {"date": m, "open": m in reportable}
                for m in (date(year, n, 1) for n in range(1, 13))
            ],
        },
    )


@org_required
@require_GET
def month(request, year, month):
    reportable = months()
    shown = next((m for m in reportable if (m.year, m.month) == (year, month)), None)
    if shown is None:
        raise Http404
    at = reportable.index(shown)  # newest first
    order = list(ITEMS)
    entries = sorted(
        ActivityRecord.objects.filter(month=shown).select_related(
            "process", "document", "confirmed_by", "good", "made_in"
        ),
        key=lambda e: (e.process.name, order.index(e.item)),
    )
    return render(
        request,
        "capture/month.html",
        {
            "month": shown,
            "newer": reportable[at - 1] if at else None,
            "older": reportable[at + 1] if at + 1 < len(reportable) else None,
            "entries": entries,
            "has_process": Process.objects.exists(),
        },
    )
