"""Remove a person's name and email address on their request: DPDP Act 2023, section 12(3).

Shows what it would do; changes nothing without --confirm. Rows that can never be changed (the
activity log, evidence binders) keep the email address, and are listed so the reply can say so.
"""

import json
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from core import audit
from core.models import AuditEvent, LoginCode, Membership, Organisation, User
from core.tenancy import tenant

KEEP_LOGS = timedelta(days=365)  # DPDP Rules 2025, rule 8(3): at least one year from the processing


class Command(BaseCommand):
    help = "Remove a person's name and email address, keeping the records the law requires."

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument("--confirm", action="store_true", help="Make the change.")

    def handle(self, email, confirm, **options):
        from capture.models import EvidenceBinder, ShareLink

        email = email.strip().lower()
        user = User.objects.filter(email=email).first()
        last = [user.last_login, user.date_joined] if user else []
        found = []  # (org, links, binders, logged)
        for org in Organisation.objects.order_by("name"):
            with tenant(org.id):
                mine = Q(details__recipient__iexact=email) | Q(details__email__iexact=email)
                if user:
                    mine |= Q(actor=user)
                last.append(AuditEvent.objects.filter(mine).aggregate(Max("at"))["at__max"])
                links = list(ShareLink.objects.filter(email__iexact=email))
                binders = [
                    b
                    for b in EvidenceBinder.objects.order_by("year", "version")
                    if email in json.dumps(b.details).lower()
                ]
                logged = AuditEvent.objects.filter(
                    Q(details__recipient__iexact=email) | Q(details__email__iexact=email)
                ).count()
                member = user and Membership.objects.filter(user=user, organisation=org).exists()
                if links or binders or logged or member or last[-1]:
                    found.append((org, links, binders, logged))
        if not user and not found:
            raise CommandError(f"Nothing is kept about {email}.")
        latest = max((t for t in last if t), default=None)
        if latest and latest > timezone.now() - KEEP_LOGS:
            until = timezone.localtime(latest + KEEP_LOGS).date()
            raise CommandError(
                f"{email} was last active on {timezone.localtime(latest):%d %b %Y}. Logs must be kept "
                f"for a year (DPDP Rules 2025, rule 8(3)), so this can be done from {until:%d %b %Y}."
            )

        name = f"former-user-{user.pk}@removed.invalid" if user else None
        write = self.stdout.write
        write("Changed:")
        if user:
            write(f"  The account becomes {name}: no name, no login, no companies.")
            write("  The activity log shows that name in place of the email address.")
        for org, links, _, _ in found:
            for link in links:
                write(f"  {org}: the link {link.id} loses the name and email it was sent to.")
        write("Kept, because it can never be changed and must be kept for six years after the year")
        write("it covers ((EU) 2025/2547, Annex II, point A.2(4)):")
        kept = False
        for org, _, binders, logged in found:
            for b in binders:
                write(f"  {org}: evidence binder {b.year}, version {b.version}")
                kept = True
            if logged:
                write(f"  {org}: {logged} entr{'y' if logged == 1 else 'ies'} in the activity log")
                kept = True
        if not kept:
            write("  Nothing.")
        write("Documents companies uploaded aren't searched. Ask each company above.")
        if not confirm:
            write("Nothing was changed. Run again with --confirm to make the change.")
            return

        with transaction.atomic():
            if user:
                user.email, user.first_name, user.last_name = name, "", ""
                user.is_active = user.is_staff = user.is_superuser = False
                user.set_unusable_password()
                user.save()
                Membership.objects.filter(user=user).delete()
            LoginCode.objects.filter(email=email).delete()
            now = timezone.now()
            for org, links, _, _ in found:
                with tenant(org.id):
                    for link in links:
                        link.name = "Removed on request"
                        link.email = f"former-recipient-{link.id.hex[:12]}@removed.invalid"
                        link.withdrawn_at = link.withdrawn_at or now
                        link.save()
                    audit.record(
                        org,
                        None,
                        "person.anonymise",
                        target=name or "Link recipient",
                        links=len(links),
                    )
        self.stdout.write(self.style.SUCCESS("Done."))
