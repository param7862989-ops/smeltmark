"""The checks page: what to fix before the year's emissions can be calculated."""

from django.http import Http404
from django.shortcuts import render
from django.utils.timezone import localdate
from django.views.decorators.http import require_GET

from core.access import org_required
from core.words import say

from . import checks as rules
from .forms import FIRST_MONTH
from .models import Process


@org_required
@require_GET
def checks(request, year=None):
    this_year = localdate().year
    year = year or this_year
    if not FIRST_MONTH.year <= year <= this_year:
        raise Http404
    found = rules.run(year)
    finished = rules.finished_months(year)
    return render(
        request,
        "capture/checks.html",
        {
            "year": year,
            "years": range(FIRST_MONTH.year, this_year + 1),
            "groups": [
                (say("Fix these first"), [f for f in found if f.must_fix]),
                (say("Worth checking"), [f for f in found if not f.must_fix]),
            ],
            "found": found,
            "last": finished[-1] if finished else None,
            "has_process": Process.objects.exists(),
        },
    )
