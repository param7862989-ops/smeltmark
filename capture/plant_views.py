"""The plant and its production processes."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from core import audit
from core.access import edit_required, org_required
from core.words import say, t

from .forms import InstallationForm, ProcessForm
from .models import Installation, Process


def _save(request, form, what, before=None, **fixed):
    obj = form.save(commit=False)
    obj.organisation = request.org
    for name, value in fixed.items():
        setattr(obj, name, value)
    with transaction.atomic():
        obj.save()
        details = {"before": before} if before else {}
        audit.record(
            request.org,
            request.user,
            f"{what}.{'edit' if before else 'add'}",
            target=obj.name,
            id=str(obj.id),
            **details,
            after=obj.facts(),
        )
    messages.success(request, t(say("%(obj)s saved.", obj=obj)))


def _render_plant(request, process_form=None):
    plant = Installation.objects.first()
    return render(
        request,
        "capture/plant.html",
        {
            "plant": plant,
            "plant_form": None if plant else InstallationForm(),
            "processes": Process.objects.all(),
            "process_form": process_form or ProcessForm(),
        },
    )


@org_required
@require_GET
def plant(request):
    return _render_plant(request)


@edit_required
@require_http_methods(["GET", "POST"])
def plant_edit(request):
    current = Installation.objects.first()
    before = current.facts() if current else None
    form = InstallationForm(request.POST or None, instance=current)
    if request.method == "POST" and form.is_valid():
        _save(request, form, "plant", before)
        return redirect("plant")
    title = say("Edit plant") if current else say("Set up your plant")
    return render(request, "capture/plant_form.html", {"form": form, "title": title})


@edit_required
@require_POST
def process_add(request):
    installation = Installation.objects.first()
    if installation is None:
        messages.error(request, t(say("Set up your plant first.")))
        return redirect("plant")
    form = ProcessForm(request.POST)
    if form.is_valid():
        _save(request, form, "process", installation=installation)
        return redirect("plant")
    return _render_plant(request, form)


@edit_required
@require_http_methods(["GET", "POST"])
def process_edit(request, process_id):
    process = get_object_or_404(Process, pk=process_id)
    before = process.facts()
    form = ProcessForm(request.POST or None, instance=process)
    if request.method == "POST" and form.is_valid():
        _save(request, form, "process", before)
        return redirect("plant")
    return render(
        request,
        "capture/plant_form.html",
        {
            "form": form,
            "title": say("Edit %(name)s", name=before["name"]),
            "process_id": process_id,
        },
    )


@edit_required
@require_POST
def process_remove(request, process_id):
    process = get_object_or_404(Process, pk=process_id)
    used = (process.entries, process.passed_on, process.carbon_readings)
    if any(rows.exists() for rows in used):
        messages.error(
            request,
            t(
                say(
                    "%(process)s has numbers recorded against it, so it can't be removed.",
                    process=process,
                )
            ),
        )
        return redirect("process", process.id)
    with transaction.atomic():
        before = process.facts()
        process.delete()
        audit.record(
            request.org,
            request.user,
            "process.remove",
            target=process.name,
            id=str(process_id),
            before=before,
        )
    messages.success(request, t(say("%(process)s removed.", process=process)))
    return redirect("plant")
