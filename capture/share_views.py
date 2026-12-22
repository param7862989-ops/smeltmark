"""Sharing with a verifier or a buyer: the company's page of links, and what the other person sees.

`opened` and `opened_file` are the only pages of the app that need no account."""

import time
from functools import wraps

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from core import audit, otp
from core.access import edit_required, org_required
from core.models import AuditEvent
from core.tenancy import tenant
from core.words import say, t

from . import binder
from . import shares as work
from .binder_views import binder_zip, index_pdf
from .forms import ShareForm
from .models import EmissionsReport, EvidenceBinder, ShareLink
from .monitoring_views import plan_pdf
from .report_views import report_pdf

SEEN = ("share.view", "share.download")
STAYS_OPEN = 12 * 3600  # seconds until the next code


# --- the company's side -----------------------------------------------------


def _page(request, form=None):
    links = list(
        ShareLink.objects.select_related("made_by", "binder__report", "report", "organisation")
    )
    seen = {}
    ids = [str(link.id) for link in links]
    for event in AuditEvent.objects.filter(action__in=SEEN, details__link__in=ids):
        seen.setdefault(event.details["link"], []).append(event)
    newest = {  # the newest version of each thing, by year
        model: dict(model.objects.order_by("version").values_list("year", "version"))
        for model in (EvidenceBinder, EmissionsReport)
    }
    for link in links:
        thing = link.binder or link.report
        link.seen = seen.get(str(link.id), [])
        link.outdated = thing.version < newest[type(thing)][thing.year]
        if link.live and request.can_edit:
            link.url = request.build_absolute_uri(reverse("share", args=[work.token(link)]))
    form = form or ShareForm()
    return render(request, "capture/shares.html", {"links": links, "form": form})


@org_required
@require_http_methods(["GET", "POST"])
def shares(request):
    return _add(request) if request.method == "POST" else _page(request)


@edit_required
def _add(request):
    form = ShareForm(request.POST)
    if not form.is_valid():
        return _page(request, form)
    with transaction.atomic():
        link = form.save(request.org, request.user)
        audit.record(
            request.org,
            request.user,
            "share.add",
            target=str(link),
            link=str(link.id),
            name=link.name,
            email=link.email,
            expires_at=link.expires_at.isoformat(),
        )
    messages.success(
        request, t(say("Link made. Copy it below and send it to %(name)s.", name=link.name))
    )
    return redirect("shares")


@edit_required
@require_POST
def withdraw(request, link_id):
    link = get_object_or_404(ShareLink, pk=link_id)
    if link.live:
        with transaction.atomic():
            link.withdrawn_at = timezone.now()
            link.save(update_fields=["withdrawn_at"])
            audit.record(
                request.org,
                request.user,
                "share.withdraw",
                target=str(link),
                link=str(link.id),
                email=link.email,
            )
    messages.success(request, t(say("The link for %(name)s no longer works.", name=link.name)))
    return redirect("shares")


# --- the other person's side ------------------------------------------------


def _with_link(view):
    """Find the link an address stands for, and open its company's rows for this request only,
    whoever else is signed in here. Dead links get a page that says so."""

    @wraps(view)
    @cache_control(private=True, no_store=True)
    def wrapped(request, token, **kwargs):
        ids = work.ids(token)
        if ids is None:
            return _ended(request, None)
        with tenant(ids[0]):
            rows = ShareLink.objects.select_related(
                "organisation", "report", "binder__report__run", "binder__plan"
            )
            link = rows.filter(pk=ids[1]).first()
            if link is None or not link.live:
                return _ended(request, link)
            response = view(request, link, token, **kwargs)
        response["X-Robots-Tag"] = "noindex"
        return response

    return wrapped


def _ended(request, link):
    return render(request, "capture/share_ended.html", {"link": link}, status=410 if link else 404)


def _is_open(request, link) -> bool:
    return request.session.get(f"share:{link.id}", 0) > time.time()


def _files(link) -> dict:
    """What a link leads to: name in the address -> (title, what it is, how to send it)."""
    if link.report:
        return {
            "summary": (
                say("Summary of the emissions report"),
                say("PDF: emissions per tonne of each product, and how they were worked out"),
                lambda: report_pdf(link.report, summary=True),
            )
        }
    made = link.binder
    return {
        "binder": (
            say("Evidence binder"),
            say("ZIP: everything below, and every document behind the numbers"),
            lambda: binder_zip(made),
        ),
        "index": (
            say("Index of the binder"),
            say("PDF: which document each number comes from, and who confirmed it"),
            lambda: index_pdf(made),
        ),
        "report": (say("Emissions report"), "PDF", lambda: report_pdf(made.report)),
        "plan": (say("Monitoring plan"), "PDF", lambda: plan_pdf(made.plan)),
    }


def _log(link, action, **details):
    audit.record(
        link.organisation,
        None,
        action,
        target=str(link),
        link=str(link.id),
        recipient=link.email,
        **details,
    )


@_with_link
@require_http_methods(["GET", "POST"])
def opened(request, link, token):
    if request.method == "GET" and _is_open(request, link):
        _log(link, "share.view")
        files = [(name, title, what) for name, (title, what, _) in _files(link).items()]
        return render(request, "capture/share.html", {"link": link, "token": token, "files": files})
    error = None
    if "code" in request.POST:
        if work.check_code(link, request.POST["code"]):
            request.session.cycle_key()
            request.session[f"share:{link.id}"] = time.time() + STAYS_OPEN
            return redirect("share", token)
        error = say("That code is wrong or has expired.")
    elif request.method == "POST":
        try:
            sent = work.send_code(link)
        except otp.NotSent:
            error = say("The email couldn't be sent. Try again in a few minutes.")
        else:
            if sent:
                return redirect(reverse("share", args=[token]) + "?sent=1")
            error = say("Too many codes were sent. Try again in an hour.")
    context = {
        "link": link,
        "email": work.masked(link.email),
        "sent": "sent" in request.GET or "code" in request.POST,
        "digits": work.DIGITS,
        "error": error,
    }
    return render(request, "capture/share_code.html", context)


@_with_link
@require_GET
def opened_file(request, link, token, name):
    if not _is_open(request, link):
        return redirect("share", token)
    files = _files(link)
    if name not in files:
        raise Http404
    title, _, send = files[name]
    try:
        response = send()
    except binder.Damaged:
        messages.error(
            request, t(say("This file can't be opened. Ask the person who sent the link."))
        )
        return redirect("share", token)
    _log(link, "share.download", file=title)
    return response
