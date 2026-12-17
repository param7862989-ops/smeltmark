from django import template

register = template.Library()


@register.filter
def amount(value):
    """41200.500000 -> 41,200.5"""
    return f"{value.normalize():,f}"
