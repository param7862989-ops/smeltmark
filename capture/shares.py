"""Links that show one person outside the company one thing, until a set day.

The address of a link is signed, not stored: it holds the ids of the company and of the link, so a
request without an account knows whose rows to open, and row-level security does the rest."""

import base64
import uuid

from django.core.signing import BadSignature, Signer

from core import otp
from core.words import say, t

from .models import ShareLink

_signer = Signer(salt="capture.shares", sep=".")
DIGITS = 8  # longer than a login code: a link can be forwarded, and then guessed at for weeks


def token(link: ShareLink) -> str:
    ids = link.organisation_id.bytes + link.id.bytes
    return _signer.sign(base64.urlsafe_b64encode(ids).decode().rstrip("="))


def ids(token: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    """The company and the link, or None if we didn't make this address."""
    try:
        found = base64.urlsafe_b64decode(_signer.unsign(token) + "=")
    except BadSignature:
        return None
    return uuid.UUID(bytes=found[:16]), uuid.UUID(bytes=found[16:])


def send_code(link: ShareLink) -> bool:
    return otp.send_code(
        f"share:{link.id}",
        link.email,
        t(say("Your code to open a shared file")),
        t(
            say(
                "%(company)s shared a file with you on Smeltmark. Your code is {}.",
                company=link.organisation.name,
            )
        ),
        DIGITS,
    )


def check_code(link: ShareLink, code: str) -> bool:
    return otp.check_code(f"share:{link.id}", code)


def masked(email: str) -> str:
    """Enough for the right person to know which inbox to look in."""
    name, _, domain = email.partition("@")
    return f"{name[0]}•••@{domain}"
