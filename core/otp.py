"""One-time codes by email, for logging in and for opening a shared link. A code is valid for 10
minutes and 5 tries."""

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


def _hash(key: str, code: str) -> str:
    return hmac.new(
        settings.SECRET_KEY.encode(), f"{key}:{code}".encode(), hashlib.sha256
    ).hexdigest()


def issue_code(email: str) -> None:
    """Send a code if the email belongs to an active user. Says nothing either way,
    so the form can't be used to find out who has an account."""
    email = email.strip().lower()
    if not User.objects.filter(email=email, is_active=True).exists():
        return
    send_code(email, email, "Your Smeltmark login code", "Your login code is {}.")


def send_code(key: str, to: str, subject: str, text: str, digits: int = 6) -> bool:
    """Email a code that only counts for `key`. False if too many were sent in the last hour."""
    recent = LoginCode.objects.filter(
        email=key, created_at__gte=timezone.now() - timedelta(hours=1)
    )
    if recent.count() >= MAX_CODES_PER_HOUR:
        return False
    code = f"{secrets.randbelow(10**digits):0{digits}d}"
    LoginCode.objects.filter(email=key, used=False).update(used=True)  # one live code at a time
    LoginCode.objects.create(email=key, code_hash=_hash(key, code), expires_at=timezone.now() + TTL)
    send_mail(subject, f"{text.replace('{}', code)} It expires in 10 minutes.", None, [to])
    return True


def verify_code(email: str, code: str) -> User | None:
    email = email.strip().lower()
    if not check_code(email, code):
        return None
    return User.objects.filter(email=email, is_active=True).first()


def check_code(key: str, code: str) -> bool:
    code = code.strip()
    with transaction.atomic():
        lc = (
            LoginCode.objects.select_for_update()
            .filter(email=key, used=False, expires_at__gt=timezone.now())
            .order_by("-created_at")
            .first()
        )
        if lc is None or lc.attempts >= MAX_ATTEMPTS:
            return False
        if not hmac.compare_digest(lc.code_hash, _hash(key, code)):
            lc.attempts += 1
            lc.save(update_fields=["attempts"])
            return False
        lc.used = True
        lc.save(update_fields=["used"])
    return True
