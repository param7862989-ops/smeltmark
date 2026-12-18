from decimal import ROUND_HALF_UP, Decimal

from django import template

register = template.Library()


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
