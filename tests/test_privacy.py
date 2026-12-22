"""The privacy page and removing a person: DPDP Act 2023 and DPDP Rules 2025."""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone
from test_binder import filled
from test_emissions import plant, today
from test_shares import come_in, made, ready, share, visitor

from capture.models import EvidenceBinder, ShareLink
from core import otp
from core.models import AuditEvent, LoginCode, Membership, User
from core.tenancy import tenant

pytestmark = pytest.mark.django_db
__all__ = ["filled", "made", "plant", "ready", "today", "visitor"]  # fixtures
LATER = timedelta(days=366)


def test_the_page_is_open_to_everyone_and_names_the_contact(client, settings):
    settings.PRIVACY_CONTACT_NAME = "Asha Mehta"
    settings.PRIVACY_CONTACT_EMAIL = "privacy@smeltmark.example"
    html = client.get("/privacy/").content.decode()
    assert "Asha Mehta" in html and 'href="mailto:privacy@smeltmark.example"' in html
    for point in ("section 11", "Section 12(3)", "Section 14", "90 days", "Data Protection Board"):
        assert point in html
    assert 'href="/privacy/"' in client.get("/login/").content.decode()


def test_without_a_contact_the_page_says_so(client, settings):
    settings.PRIVACY_CONTACT_EMAIL = ""
    assert "No contact has been set up" in client.get("/privacy/").content.decode()


def remove(email, *args, later=True, monkeypatch=None):
    if later:
        now = timezone.now() + LATER
        monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    out = __import__("io").StringIO()
    call_command("anonymise", email, *args, stdout=out)
    return out.getvalue()


def test_nobody_is_removed_within_a_year_of_their_last_activity(two_orgs):
    _, _, user, _ = two_orgs
    user.last_login = timezone.now()
    user.save()
    with pytest.raises(CommandError, match="rule 8\\(3\\).*can be done from"):
        call_command("anonymise", user.email)


def test_an_unknown_address_is_said_to_be_unknown():
    with pytest.raises(CommandError, match="Nothing is kept about nobody@example.com"):
        call_command("anonymise", "Nobody@Example.com")


def test_without_confirm_nothing_changes(made, monkeypatch):
    _, user = made
    out = remove(user.email, monkeypatch=monkeypatch)
    assert "evidence binder 2026, version 1" in out and "Nothing was changed" in out
    assert User.objects.get(pk=user.pk).email == user.email


def test_a_user_is_removed_and_the_kept_records_are_listed(client, visitor, made, monkeypatch):
    org, user = made
    _, url = share(client, org, user, "binder")
    come_in(visitor, url)
    otp.issue_code(user.email)
    with tenant(org.id):
        before = EvidenceBinder.objects.get().details
    out = remove(user.email, "--confirm", monkeypatch=monkeypatch)

    gone = User.objects.get(pk=user.pk)
    assert gone.email == f"former-user-{user.pk}@removed.invalid"
    assert not (gone.is_active or gone.has_usable_password() or gone.first_name)
    assert not Membership.objects.filter(user=gone).exists()
    assert not LoginCode.objects.filter(email=user.email).exists()
    assert client.get("/documents/").status_code == 302  # logged out
    with tenant(org.id):
        assert EvidenceBinder.objects.get().details == before  # kept, and listed
        event = AuditEvent.objects.get(action="person.anonymise")
        assert ShareLink.objects.get().email == "anna@verifier.example"  # someone else's link
    assert event.actor is None and event.target == gone.email
    assert "evidence binder 2026, version 1" in out and "Done." in out


def test_a_link_recipient_is_removed_and_the_link_ends(client, visitor, made, monkeypatch):
    org, user = made
    link, url = share(client, org, user, "binder")
    come_in(visitor, url)
    out = remove("anna@verifier.example", "--confirm", monkeypatch=monkeypatch)
    with tenant(org.id):
        link = ShareLink.objects.get()
        opened = AuditEvent.objects.get(action="share.view")
    assert opened.details["recipient"] == "anna@verifier.example"  # never changed, so listed
    assert link.name == "Removed on request" and link.email.endswith("@removed.invalid")
    assert link.withdrawn_at is not None and "entries in the activity log" in out
    assert User.objects.get(pk=user.pk).is_active
