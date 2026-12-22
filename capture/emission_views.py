"""The emissions pages: calculate a year, and look at any calculation made so far."""

from datetime import date

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.timezone import localdate
from django.views.decorators.http import require_GET, require_POST

from core.access import edit_required, org_required
from core.words import say, t

from . import emissions as work
from .forms import FIRST_MONTH
from .models import CalculationRun


def _valid(year) -> int:
    this_year = localdate().year
    year = year or this_year
    if not FIRST_MONTH.year <= year <= this_year:
        raise Http404
    return year


@org_required
@require_GET
def emissions(request, year=None):
    year = _valid(year)
    runs = CalculationRun.objects.filter(year=year).select_related("calculated_by")
    return _page(request, year, runs.first())


@org_required
@require_GET
def run(request, run_id):
    shown = get_object_or_404(CalculationRun.objects.select_related("calculated_by"), pk=run_id)
    return _page(request, shown.year, shown)


def _page(request, year, shown):
    runs = list(
        CalculationRun.objects.filter(year=year)
        .select_related("calculated_by")
        .defer("inputs", "results")
    )
    latest = runs[0] if runs else None
    problems, changed = [], False
    try:
        now = work.prepare(year)
        changed = bool(latest) and not work.same(latest, *now)
    except work.Refused as e:
        problems = e.problems
    return render(
        request,
        "capture/emissions.html",
        {
            "year": year,
            "years": range(FIRST_MONTH.year, localdate().year + 1),
            "run": shown,
            "processes": _for_page(shown) if shown else [],
            "latest": latest,
            "runs": runs,
            "problems": problems,
            "changed": changed,
        },
    )


def _for_page(shown) -> list[dict]:
    """The stored results, with months as dates so the page can write them out."""
    processes = shown.results["processes"]
    for p in processes:
        for entries in (p["output_entries"], *(line["entries"] for line in p["lines"])):
            for e in entries:
                e["month"] = date.fromisoformat(e["month"])
    return processes


@edit_required
@require_POST
def calculate(request, year):
    year = _valid(year)
    try:
        made, new = work.calculate(request.org, request.user, year)
    except work.Refused:
        messages.error(
            request, t(say("%(year)s can't be calculated yet. The reasons are below.", year=year))
        )
        return redirect("emissions_year", year)
    if new:
        messages.success(
            request,
            t(
                say(
                    "Calculated %(year)s up to %(month)s.",
                    year=year,
                    month=say(f"{made.through:%B}"),
                )
            ),
        )
    else:
        messages.success(request, t(say("Nothing has changed since the last calculation.")))
    return redirect("emissions_year", year)
