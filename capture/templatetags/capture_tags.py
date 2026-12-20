from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from django import template
from django.utils.timezone import localtime

from ..models import format_cn

register = template.Library()
register.filter("cn", format_cn)


@register.filter
def amount(value):
    """41200.500000 -> 41,200.5"""
    return f"{value.normalize():,f}"


@register.filter
def rounded(value, places):
    """ "2.8263157" with 3 places -> 2.826. Takes the text a calculation is stored as."""
    return amount(Decimal(value).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP))


@register.filter
def percent(value):
    """0.404 -> 40%"""
    share = Decimal(value) * 100
    return "under 1%" if 0 < share < 1 else f"{share.quantize(Decimal(1), ROUND_HALF_UP)}%"


@register.filter
def percent_exact(value):
    """ "0.975" -> 97.5%"""
    return f"{amount(Decimal(value) * 100)}%"


@register.filter
def month(value):
    """ "2026-01-01" -> January 2026. Takes the text a calculation is stored as."""
    return f"{date.fromisoformat(value):%B %Y}"


@register.filter
def day(value):
    """ "2026-03-17T06:10:00+00:00" -> 17 Mar 2026, where the plant is."""
    at = localtime(datetime.fromisoformat(value))
    return f"{at.day} {at:%b %Y}"
