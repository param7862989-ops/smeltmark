"""The monitoring plan page, and the forms that fill the plan in."""

from django.contrib import messages
from django.db.models import ProtectedError
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.timezone import localdate
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from core.access import edit_required, org_required
from core.words import say, t

from . import monitoring as work
from .emission_views import _valid
from .forms import (
    FIRST_MONTH,
    ChangesForm,
    MeterForm,
    MethodForm,
    PlanDetailsForm,
    ProcessPlanForm,
)
from .models import ITEMS, MEASURED, Meter, MonitoringPlan, PlanDetails, Process, StreamMethod
from .supplier_views import remove_row, save_form

TWICE = say("Someone else saved this a moment ago. Open it again and check it.")


def _page(request, year, changes=None):
    missing = work.missing(year)
    made = list(MonitoringPlan.objects.filter(year=year).select_related("made_by"))
    details = PlanDetails.objects.first() or PlanDetails()
    flows = work.streams(year)
    current = bool(made) and not missing and work.is_current(made[0], request.org)
    return render(
        request,
        "capture/monitoring.html",
        {
            "year": year,
            "years": range(FIRST_MONTH.year, localdate().year + 1),
            "missing": missing,
            "plans": made,
            "current": current,
            "changes": changes or (ChangesForm() if work.latest() and not current else None),
            "flows": flows,
            "items": [(key, ITEMS[key].label) for key in MEASURED if key != "output"],
            "meters": Meter.objects.all(),
            "details": [
                (PlanDetails._meta.get_field(name).verbose_name, getattr(details, name))
                for name in PlanDetails.TEXTS
            ],
        },
    )


@org_required
@require_GET
def plan(request, year=None):
    return _page(request, _valid(year))


@edit_required
@require_POST
def plan_make(request, year):
    year = _valid(year)
    changes = ""
    if work.latest():
        form = ChangesForm(request.POST)
        if form.is_valid():
            changes = form.cleaned_data["changes"]
        elif request.POST.get("changes"):
            return _page(request, year, form)
    try:
        made, new = work.make(request.org, request.user, year, changes)
    except work.NotReady:
        messages.error(request, t(say("The plan can't be made yet. What it needs is below.")))
    except work.NeedsReason:
        return _page(request, year, form)
    else:
        said = (
            say("%(made)s made.", made=made)
            if new
            else say("Nothing has changed since version %(version)s.", version=made.version)
        )
        messages.success(request, t(said))
    return redirect("plan_year", year)


@org_required
@require_GET
@cache_control(private=True, no_store=True)
def plan_file(request, plan_id):
    return plan_pdf(get_object_or_404(MonitoringPlan, pk=plan_id))


def plan_pdf(made):
    name = f"Monitoring plan {made.year} v{made.version}.pdf"
    return FileResponse(made.file.open("rb"), content_type="application/pdf", filename=name)


# --- filling it in ----------------------------------------------------------


def _edit(request, year, form, title, what, before=None, duplicate=TWICE, **more):
    """Show one form of the plan, or save it and go back to the plan."""
    if (
        request.method == "POST"
        and form.is_valid()
        and save_form(request, form, what, duplicate, before)
    ):
        return redirect("plan_year", year)
    return render(
        request, "capture/monitoring_form.html", {"form": form, "title": title, "year": year} | more
    )


@edit_required
@require_http_methods(["GET", "POST"])
def details_edit(request, year):
    year, row = _valid(year), PlanDetails.objects.first()
    before = row.facts() if row else None
    form = PlanDetailsForm(request.POST or None, instance=row)
    return _edit(request, year, form, say("Plant and controls"), "plan.details", before)


@edit_required
@require_http_methods(["GET", "POST"])
def process_plan(request, year, process_id):
    year, process = _valid(year), get_object_or_404(Process, pk=process_id)
    before, name = process.facts(), str(process)
    form = ProcessPlanForm(request.POST or None, instance=process)
    return _edit(request, year, form, name, "process", before)


@edit_required
@require_http_methods(["GET", "POST"])
def meter_edit(request, year, meter_id=None):
    year = _valid(year)
    row = get_object_or_404(Meter, pk=meter_id) if meter_id else None
    before, title = (
        (row.facts(), say("Edit %(row)s", row=row)) if row else (None, say("Add a meter or scale"))
    )
    form = MeterForm(request.POST or None, instance=row)
    taken = say("There is already one with this name.")
    return _edit(request, year, form, title, "meter", before, taken, meter=row)


@edit_required
@require_POST
def meter_remove(request, year, meter_id):
    row = get_object_or_404(Meter, pk=meter_id)
    try:
        remove_row(request, row, "meter")
    except ProtectedError:
        messages.error(
            request, t(say("%(row)s is still used in the plan, so it can't be removed.", row=row))
        )
    return redirect("plan_year", _valid(year))


def _stream(year, process_id, item) -> work.Stream:
    """What the plan says about one fuel, material or product, whether it is recorded or not."""
    process = get_object_or_404(Process, pk=process_id)
    if item not in MEASURED:
        raise Http404
    rows = next(rows for p, rows in work.streams(year) if p == process)
    found = next((s for s in rows if s.item == item), None)
    return found or work.Stream(process, item, False, False, None, [])


@edit_required
@require_GET
def method_new(request, year):
    """From "add something you will use later" to its form."""
    process = next(
        (p for p in Process.objects.all() if str(p.pk) == request.GET.get("process")), None
    )
    item = request.GET.get("item")
    if process is None or item not in MEASURED:
        raise Http404
    return redirect("plan_method", _valid(year), process.pk, item)


@edit_required
@require_http_methods(["GET", "POST"])
def method_edit(request, year, process_id, item):
    year = _valid(year)
    stream = _stream(year, process_id, item)
    row = stream.method
    before = row.facts() if row else None
    form = MethodForm(
        request.POST or None,
        instance=row or StreamMethod(process=stream.process, item=item),
        stream=stream,
    )
    title = say("%(item)s, %(process)s", item=stream.label, process=stream.process)
    return _edit(
        request,
        year,
        form,
        title,
        "method",
        before,
        stream=stream,
        has_meters=Meter.objects.exists(),
    )


@edit_required
@require_POST
def method_remove(request, year, process_id, item):
    row = get_object_or_404(StreamMethod, process=process_id, item=item)
    remove_row(request, row, "method")
    return redirect("plan_year", _valid(year))
