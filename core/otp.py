"""Email one-time-code login. Codes are 6 digits, valid 10 minutes, 5 tries each."""

import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from .models import LoginCode, User

TTL = timedelta(minutes=10)
MAX_ATTEMPTS = 5
MAX_CODES_PER_HOUR = 5


def _hash(email: str, code: str) -> str:
    return hmac.new(
        settings.SECRET_KEY.encode(), f"{email}:{code}".encode(), hashlib.sha256
    ).hexdigest()


def issue_code(email: str) -> None:
    """Send a code if the email belongs to an active user. Says nothing either way,
    so the form can't be used to find out who has an account."""
    email = email.strip().lower()
    if not User.objects.filter(email=email, is_active=True).exists():
        return
    recent = LoginCode.objects.filter(
        email=email, created_at__gte=timezone.now() - timedelta(hours=1)
    )
    if recent.count() >= MAX_CODES_PER_HOUR:
        return
    code = f"{secrets.randbelow(10**6):06d}"
    LoginCode.objects.filter(email=email, used=False).update(used=True)  # one live code at a time
    LoginCode.objects.create(
        email=email, code_hash=_hash(email, code), expires_at=timezone.now() + TTL
    )
    send_mail(
        "Your Smeltmark login code",
        f"Your login code is {code}. It expires in 10 minutes.",
        None,
        [email],
    )


def verify_code(email: str, code: str) -> User | None:
    email, code = email.strip().lower(), code.strip()
    with transaction.atomic():
        lc = (
            LoginCode.objects.select_for_update()
            .filter(email=email, used=False, expires_at__gt=timezone.now())
            .order_by("-created_at")
            .first()
        )
        if lc is None or lc.attempts >= MAX_ATTEMPTS:
            return None
        if not hmac.compare_digest(lc.code_hash, _hash(email, code)):
            lc.attempts += 1
            lc.save(update_fields=["attempts"])
            return None
        lc.used = True
        lc.save(update_fields=["used"])
    return User.objects.filter(email=email, is_active=True).first()
