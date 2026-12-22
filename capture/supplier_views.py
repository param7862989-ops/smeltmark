"""What the plant buys that brings emissions with it, and what its makers' reports say."""

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.timezone import localdate
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from cbam_engine import EU_2025_2547_V2, default_value
from cbam_engine.defaults import EXEMPT
from core import audit
from core.access import edit_required, org_required
from core.words import say, t

from .forms import FIRST_MONTH, FiguresForm, SuppliedGoodForm
from .models import SourceDocument, SuppliedGood, SupplierFigures

REPORT = SourceDocument.Kind.VERIFICATION_REPORT


def save_form(request, form, what, duplicate, before=None, **fixed) -> bool:
    """Save a valid form. False if someone else got there first."""
    row = form.save(commit=False)
    row.organisation = request.org
    for name, value in fixed.items():
        setattr(row, name, value)
    try:
        with transaction.atomic():
            row.save()
            details = {"before": before} if before else {}
            audit.record(
                request.org,
                request.user,
                f"{what}.{'edit' if before else 'add'}",
                target=str(row)[:200],
                id=str(row.id),
                **details,
                after=row.facts(),
            )
    except IntegrityError:
        form.add_error(None, duplicate)
        return False
    messages.success(request, t(say("%(row)s saved.", row=row)))
    return True


def remove_row(request, row, what):
    row_id, name, before = str(row.id), str(row), row.facts()
    with transaction.atomic():
        row.delete()
        audit.record(
            request.org, request.user, f"{what}.remove", name[:200], id=row_id, before=before
        )
    messages.success(request, t(say("%(name)s removed.", name=name)))


# --- what the plant buys ----------------------------------------------------


def _years(good) -> list[dict]:
    """For each year so far, newest first: the maker's verified figures, or the EU default value
    that applies without them."""
    reported = {f.year: f for f in good.figures.all()}
    years = []
    for year in range(localdate().year, FIRST_MONTH.year - 1, -1):
        try:
            default = default_value(good.cn_code, good.country, year, EU_2025_2547_V2).value.value
        except ValueError:
            default = None  # not a code the EU lists; the page says so
        years.append({"year": year, "figures": reported.get(year), "default": default})
    return years


def _render_suppliers(request, form=None):
    goods = list(SuppliedGood.objects.prefetch_related("figures__document"))
    for good in goods:
        good.exempt = good.country in EXEMPT
        good.years = _years(good)
    return render(
        request,
        "capture/suppliers.html",
        {"goods": goods, "form": form or SuppliedGoodForm(), "report": REPORT},
    )


@org_required
@require_GET
def suppliers(request):
    return _render_suppliers(request)


@edit_required
@require_POST
def good_add(request):
    form = SuppliedGoodForm(request.POST)
    if form.is_valid() and save_form(
        request, form, "supplier", say("This is already in the list.")
    ):
        return redirect("suppliers")
    return _render_suppliers(request, form)


@edit_required
@require_http_methods(["GET", "POST"])
def good_edit(request, good_id):
    good = get_object_or_404(SuppliedGood, pk=good_id)
    title, before = str(good), good.facts()
    form = SuppliedGoodForm(request.POST or None, instance=good)
    if (
        request.method == "POST"
        and form.is_valid()
        and save_form(request, form, "supplier", say("This is already in the list."), before)
    ):
        return redirect("suppliers")
    return render(request, "capture/good.html", {"form": form, "title": title, "good_id": good_id})


@edit_required
@require_POST
def good_remove(request, good_id):
    good = get_object_or_404(SuppliedGood, pk=good_id)
    if good.entries.exists() or good.figures.exists():
        messages.error(
            request,
            t(say("%(good)s has numbers recorded against it, so it can't be removed.", good=good)),
        )
        return redirect("good", good.id)
    remove_row(request, good, "supplier")
    return redirect("suppliers")


# --- figures from a verification report -------------------------------------


def render_report(request, doc, form=None):
    """A verification report beside the figures taken from it."""
    versions = doc.versions()
    has_goods = SuppliedGood.objects.exists()
    if form is None and request.can_edit and has_goods and doc == versions[0]:
        last = (
            SupplierFigures.objects.filter(document__in=versions).order_by("-confirmed_at").first()
        )
        # One report often covers several goods from the same plant.
        shared = ("year", "verifier", "registry_id")
        form = FiguresForm(initial={k: getattr(last, k) for k in shared} if last else {})
    return render(
        request,
        "capture/report.html",
        {
            "doc": doc,
            "versions": versions,
            "latest": versions[0],
            "figures": SupplierFigures.objects.filter(document__in=versions).select_related(
                "good", "document", "confirmed_by"
            ),
            "has_goods": has_goods,
            "form": form,
        },
    )


@edit_required
@require_POST
def figures_add(request, doc_id):
    doc = get_object_or_404(SourceDocument, pk=doc_id, kind=REPORT, withdrawal=None)
    latest = doc.versions()[0]
    if doc != latest:
        messages.error(
            request, t(say("This file was replaced. Enter the figures from this version."))
        )
        return redirect("document", latest.id)
    form = FiguresForm(request.POST)
    if form.is_valid() and save_form(
        request,
        form,
        "figures",
        form.duplicate_message(form.cleaned_data),
        document=doc,
        confirmed_by=request.user,
    ):
        return redirect("document", doc.id)
    return render_report(request, doc, form)


@edit_required
@require_http_methods(["GET", "POST"])
def figures_edit(request, figures_id):
    figures = get_object_or_404(
        SupplierFigures.objects.select_related("good", "document"), pk=figures_id
    )
    title, before = str(figures), figures.facts()
    doc = figures.document.versions()[0]  # confirming again is against the newest version
    form = FiguresForm(request.POST or None, instance=figures)
    if (
        request.method == "POST"
        and form.is_valid()
        and save_form(
            request,
            form,
            "figures",
            form.duplicate_message(form.cleaned_data),
            before,
            document=doc,
            confirmed_by=request.user,
        )
    ):
        return redirect("document", doc.id)
    return render(
        request,
        "capture/figures.html",
        {"form": form, "title": title, "figures_id": figures_id, "doc": doc},
    )


@edit_required
@require_POST
def figures_remove(request, figures_id):
    figures = get_object_or_404(
        SupplierFigures.objects.select_related("good", "document"), pk=figures_id
    )
    doc = figures.document.versions()[0]
    remove_row(request, figures, "figures")
    return redirect("document", doc.id)
