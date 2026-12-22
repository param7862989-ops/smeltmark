"""Finds every text the app can show, for the Hindi tests."""

import ast
import re
from pathlib import Path

from django import forms as django_forms
from django.apps import apps
from django.utils.translation.template import templatize

ROOT = Path(__file__).parent.parent
# Files for verifiers and the EU, which are always in English.
ENGLISH = ("operator_report", "operator_summary", "monitoring_plan", "evidence_index")
ENGLISH += ("_pdf_style", "_identity", "_report_start")
# Django's own messages the app shows. Its Hindi is missing, misspelt or hard to follow.
DJANGO = {
    "- Select an option -",
    "This field is required.",
    "Enter a number.",
    "Enter a whole number.",
    "Enter a valid email address.",
    "Select a valid choice. That choice is not one of the available choices.",
    "Select a valid choice. %(value)s is not one of the available choices.",
    "Ensure this value is less than or equal to %(limit_value)s.",
    "Ensure this value is greater than or equal to %(limit_value)s.",
    "mar",
    "sep",
    "nov",
    "dec",
    "September",
    "November",
    "December",
    "Ensure this value has at most %(limit_value)d character (it has %(show_value)d).",
    "Ensure this value has at most %(limit_value)d characters (it has %(show_value)d).",
    "Ensure that there are no more than %(max)s digit in total.",
    "Ensure that there are no more than %(max)s digits in total.",
    "Ensure that there are no more than %(max)s decimal place.",
    "Ensure that there are no more than %(max)s decimal places.",
    "Ensure that there are no more than %(max)s digit before the decimal point.",
    "Ensure that there are no more than %(max)s digits before the decimal point.",
}
QUOTED = r"""u?(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""


def pages() -> list[Path]:
    found = [p for app in ("core", "capture") for p in (ROOT / app / "templates").rglob("*.html")]
    return [p for p in found if p.stem not in ENGLISH]


def in_pages() -> set[str]:
    found = set()
    for page in pages():
        code = templatize(page.read_text())
        for call, args in re.findall(rf"\b(n?gettext|_)\(({QUOTED}(?:,\s*{QUOTED})?)", code):
            found |= {ast.literal_eval(q.lstrip("u")) for q in re.findall(QUOTED, args)}
    return found


def _constants(node):
    if isinstance(node, ast.IfExp):
        yield from _constants(node.body)
        yield from _constants(node.orelse)
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value


def in_code() -> set[str]:
    found = {"%(a)s and %(b)s", "%(a)s or %(b)s"}
    for app in ("core", "capture"):
        for path in (ROOT / app).glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                name = getattr(getattr(node, "func", None), "id", None)
                if name in ("say", "stored", "_", "gettext") and node.args:
                    found |= set(_constants(node.args[0]))
    return found


def in_models() -> set[str]:
    """What a choice is called, and what forms and lists call a field."""
    from capture import forms
    from capture.countries import COUNTRIES
    from capture.models import ITEM_GROUPS, ITEMS, GoodDetails, PlanDetails, YearDetails

    found = {i.label for i in ITEMS.values()} | {str(g) for g in ITEM_GROUPS.values()}
    for model in apps.get_app_config("capture").get_models():
        for field in model._meta.get_fields():
            for _, label in getattr(field, "flatchoices", None) or ():
                found.add(str(label))
            if field.name in ("id", "organisation"):  # never shown
                continue
            if model in (GoodDetails, PlanDetails, YearDetails) and hasattr(field, "verbose_name"):
                name = str(field.verbose_name)
                found |= {name, name.split(", in %")[0]}
    found |= set(apps.get_model("core.Membership").Role.values)
    for form in vars(forms).values():
        if isinstance(form, type) and issubclass(form, django_forms.BaseForm):
            for name, field in getattr(form, "base_fields", {}).items():
                found |= {str(field.label or name.replace("_", " ")), str(field.help_text)}
    return found - {label for _, label in COUNTRIES}


def everything() -> set[str]:
    found = {
        text
        for text in in_pages() | in_code() | in_models() | DJANGO
        if re.search("[A-Za-z]{2}", text)
    }
    # A field's name with a capital letter is the same text. A page looks its texts up exactly.
    exact = in_pages()
    return {t for t in found if t in exact or t[0].lower() + t[1:] not in found - {t}}
