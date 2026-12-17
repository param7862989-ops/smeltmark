"""View decorators for who may do what inside a company."""

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect


def org_required(view):
    """Signed in with a company chosen. Any role may look."""

    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.org is None:
            return redirect("home")  # shows the company chooser
        return view(request, *args, **kwargs)

    return wrapped


def edit_required(view):
    """As org_required, but only for roles that may add or change data."""

    @org_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.can_edit:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapped
