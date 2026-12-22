"""Built into every template (see TEMPLATES in the settings)."""

from django import template
from django.forms.models import ModelChoiceIterator
from django.utils.translation import get_language as now
from django.utils.translation import get_language_info

from ..words import t

register = template.Library()
register.filter("t", t)


@register.filter
def t_each(values):
    return [t(v) for v in values]


@register.filter
def in_words(field):
    """A form field whose choices are in the reader's language. What people typed isn't changed."""
    widget = field.field.widget
    choices = getattr(widget, "choices", None)
    if choices is not None and not isinstance(choices, ModelChoiceIterator):
        widget.choices = [
            (key, [(k, t(v)) for k, v in label])
            if isinstance(label, (list, tuple))
            else (key, t(label))
            for key, label in choices
        ]
    return field


@register.simple_tag
def other_language():
    """The language the page isn't in, named in its own words."""
    return get_language_info("en" if (now() or "en").startswith("hi") else "hi")
