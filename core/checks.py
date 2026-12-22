"""Checks Django runs with `manage.py check --deploy`."""

from django.conf import settings
from django.core.checks import Error, Tags, register


@register(Tags.security, deploy=True)
def privacy_contact(app_configs, **kwargs):
    if settings.PRIVACY_CONTACT_NAME and settings.PRIVACY_CONTACT_EMAIL:
        return []
    return [
        Error(
            "The privacy page names no contact person.",
            hint="Set PRIVACY_CONTACT_NAME and PRIVACY_CONTACT_EMAIL: DPDP Rules 2025, rule 9.",
            id="core.E001",
        )
    ]
