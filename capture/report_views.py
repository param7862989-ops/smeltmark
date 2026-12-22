"""The report page: what the emissions report still needs, and every report made so far."""

import io

from django.contrib import messages
from django.db import transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.timezone import localdate
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET, require_POST

from core import audit
from core.access import edit_required, org_required
from core.words import say, t

from . import binder, eu_template
from . import reports as work
from .emission_views import _valid
from .forms import FIRST_MONTH, GoodDetailsForm, YearDetailsForm, good_fields
from .models import EmissionsReport, EvidenceBinder, GoodDetails, Process, YearDetails, format_cn

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _forms(org, year, data=None):
    """The year's questions, then one small form for each good that has any."""
    details = YearDetails.objects.filter(year=year).first()
    details = details or YearDetails(organisation=org, year=year)
    stored = {(d.process_id, d.cn_code): d for d in GoodDetails.objects.filter(year=year)}
    goods = []
    for process in Process.objects.all():
        for code in filter(good_fields, process.cn_codes):
            known = stored.get((process.pk, code)) or GoodDetails(
                organisation=org, year=year, process=process, cn_code=code
            )
            form = GoodDetailsForm(data, instance=known, prefix=f"{process.pk}-{code}")
            form.title = say("CN %(code)s from %(process)s", code=format_cn(code), process=process)
            goods.append(form)
    return YearDetailsForm(data, instance=details), goods


def _page(request, year, forms=None):
    details, goods = forms or _forms(request.org, year)
    made = list(EmissionsReport.objects.filter(year=year).select_related("made_by", "run"))
    missing = work.missing(year)
    current = bool(made) and not missing and work.is_current(made[0], request.org)
    plan_problem = binder.plan_problem(request.org, year) if current else ""
    binders = list(
        EvidenceBinder.objects.filter(year=year).select_related("made_by", "report", "plan")
    )
    return render(
        request,
        "capture/reports.html",
        {
            "year": year,
            "years": range(FIRST_MONTH.year, localdate().year + 1),
            "missing": missing,
            "run": work.latest(year),
            "form": details,
            "goods": goods,
            "reports": made,
            "current": current,
            "plan_problem": plan_problem,
            "binders": binders,
            "binder_current": bool(binders)
            and current
            and not plan_problem
            and binder.is_current(binders[0], made[0], binder.plan_of(year)),
        },
    )


@org_required
@require_GET
def reports(request, year=None):
    return _page(request, _valid(year))


@edit_required
@require_POST
def details_save(request, year):
    year = _valid(year)
    details, goods = _forms(request.org, year, request.POST)
    valid = [f.is_valid() for f in (details, *goods)]  # every one, so all problems show at once
    if not all(valid):
        messages.error(request, t(say("Nothing was saved. Fix the answers marked below.")))
        return _page(request, year, (details, goods))
    with transaction.atomic():
        changed = {}
        for form in (details, *goods):
            if form.has_changed():
                saved = form.save()
                changed[getattr(form, "title", "year")] = saved.facts()
        if changed:
            audit.record(
                request.org, request.user, "report.details", target=str(year), after=changed
            )
    messages.success(request, t(say("Details for %(year)s saved.", year=year)))
    return redirect("reports_year", year)


@edit_required
@require_POST
def report_make(request, year):
    year = _valid(year)
    try:
        report, new = work.make(request.org, request.user, year)
    except work.NotReady:
        messages.error(request, t(say("The report can't be made yet. What it needs is below.")))
        return redirect("reports_year", year)
    if new:
        messages.success(request, t(say("%(report)s made.", report=report)))
    else:
        messages.success(
            request,
            t(say("Nothing has changed since version %(version)s.", version=report.version)),
        )
    return redirect("reports_year", year)


@org_required
@require_GET
@cache_control(private=True, no_store=True)
def report_file(request, report_id, summary=False):
    return report_pdf(get_object_or_404(EmissionsReport, pk=report_id), summary)


def report_pdf(report, summary=False):
    file = report.summary_file if summary else report.file
    if not file:
        raise Http404
    kind = "Summary emissions report" if summary else "Emissions report"
    draft = ", draft" if report.draft else ""
    name = f"{kind} {report.year} v{report.version}{draft}.pdf"
    return FileResponse(file.open("rb"), content_type="application/pdf", filename=name)


@org_required
@require_GET
def eu_file(request, report_id):
    """What the EU's spreadsheet is for, what is left to fill in, and the file itself."""
    report = get_object_or_404(EmissionsReport, pk=report_id)
    cannot = eu_template.cannot(report)
    return render(
        request,
        "capture/eu_file.html",
        {
            "report": report,
            "cannot": cannot,
            "left": [] if cannot else eu_template.cells(report)[1],
            "shares": [] if cannot else eu_template.shares(report),
            "version": eu_template.VERSION,
        },
    )


@org_required
@require_GET
@cache_control(private=True, no_store=True)
def eu_file_download(request, report_id):
    report = get_object_or_404(EmissionsReport, pk=report_id)
    try:
        data = eu_template.build(report)
    except eu_template.CantFill:
        return redirect("eu_file", report.id)
    audit.record(
        request.org,
        request.user,
        "report.eu_file",
        target=str(report),
        report=str(report.id),
        sha256=work.fingerprint(data),
    )
    draft = ", draft" if report.draft else ""
    return FileResponse(
        io.BytesIO(data),
        as_attachment=True,
        filename=f"EU emissions report {report.year} v{report.version}{draft}.xlsx",
        content_type=XLSX,
    )
