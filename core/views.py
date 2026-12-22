from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import audit, otp
from .models import AuditEvent, Membership
from .tenancy import set_tenant
from .words import say


def privacy(request):
    """For everyone, logged in or not: DPDP Rules 2025, rules 3, 9 and 14."""
    contact = {"name": settings.PRIVACY_CONTACT_NAME, "email": settings.PRIVACY_CONTACT_EMAIL}
    context = {"contact": contact, "alerts": bool(settings.SENTRY_DSN)}
    return render(request, "core/privacy.html", context)


@require_GET
@never_cache
def health(request):
    """For an uptime check, which looks every few minutes. TenantMiddleware has already used the
    database for this request, so when the database is down this answers with an error."""
    return HttpResponse("ok", content_type="text/plain")


def login_start(request):
    if request.method == "POST":
        email = request.POST.get("email", "")
        otp.issue_code(email)
        request.session["login_email"] = email.strip().lower()
        return redirect("login_verify")
    return render(request, "core/login.html")


def login_verify(request):
    email = request.session.get("login_email")
    if not email:
        return redirect("login")
    error = None
    if request.method == "POST":
        user = otp.verify_code(email, request.POST.get("code", ""))
        if user:
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            memberships = Membership.objects.filter(user=user)
            if memberships.count() == 1:
                return _enter_org(request, memberships.get())
            return redirect("home")
        error = say("That code is wrong or has expired.")
    return render(request, "core/verify.html", {"email": email, "error": error})


@login_required
def home(request):
    if request.org is None:
        memberships = Membership.objects.filter(user=request.user).select_related("organisation")
        return render(request, "core/choose_org.html", {"memberships": memberships})
    events = AuditEvent.objects.select_related("actor")[:50]  # RLS limits this to request.org
    return render(request, "core/home.html", {"events": events})


@login_required
@require_POST
def choose_org(request, org_id):
    return _enter_org(
        request, get_object_or_404(Membership, user=request.user, organisation_id=org_id)
    )


def _enter_org(request, membership):
    request.session["org_id"] = str(membership.organisation_id)
    set_tenant(membership.organisation_id)
    audit.record(membership.organisation, request.user, "session.start", role=membership.role)
    return redirect("home")


@require_POST
def logout_view(request):
    logout(request)
    return redirect("login")
