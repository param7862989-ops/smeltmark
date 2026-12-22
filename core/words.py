"""Hindi for people, English for everything else.

Python always writes English, whatever language the page is in, because its text also goes into
calculations, reports, the audit log and the EU's files. `say` keeps the pattern a sentence was made
from, and `t` turns the sentence into the reader's language when a page shows it."""

import re
from functools import reduce

from django.utils.translation import get_language, gettext

MONTH = re.compile(r"([A-Z][a-z]+) (\d{4})")
# Values with these names are our own words, not something a person typed, so they are translated.
OURS = ("item", "country", "month", "until")
_known: dict[str, str] = {}  # another form of one of our labels -> the label
_stored: list[tuple[str, re.Pattern]] = []


class Said(str):
    """An English sentence that remembers its pattern and what was filled in."""

    def __new__(cls, text, pattern="", values=None):
        made = super().__new__(cls, text)
        made.pattern, made.values = pattern, values or {}
        return made

    def __str__(self):
        return self  # str(...) would otherwise forget the pattern

    def lower(self):
        return Said(super().lower(), self.pattern, self.values)


def say(pattern: str, **values) -> Said:
    """The English sentence. Values are filled in like %(name)s; without any, % stands for itself."""
    values = {
        name: value if isinstance(value, str) else str(value) for name, value in values.items()
    }
    return Said(pattern % values if values else pattern, pattern, values)


def join(parts, pattern="%(a)s, %(b)s") -> str:
    """Several words as one, such as "a and b"."""
    return reduce(lambda a, b: say(pattern, a=a, b=b), parts)


def both(parts) -> str:
    return join(parts, "%(a)s and %(b)s")


def stored(pattern: str) -> str:
    """Mark a pattern whose sentences are kept in the database, where only the English is left."""
    parts = re.split(r"%\((\w+)\)s", pattern)
    names = {"month": MONTH.pattern.replace("(", "(?:"), "until": MONTH.pattern.replace("(", "(?:")}
    found = "".join(
        f"(?P<{p}>{names.get(p, '.+?')})" if n % 2 else re.escape(p) for n, p in enumerate(parts)
    )
    _stored.append((pattern, re.compile(found)))
    return pattern


def known(label: str) -> None:
    """A label that sentences also use with a small letter, or without what is in brackets."""
    for form in (label.lower(), label[0].lower() + label[1:], label.split(" (")[0].lower()):
        _known[form] = label


def t(value) -> str:
    """What a page shows, in the reader's language. English that nobody translated stays."""
    text = str(value)
    if not text or (get_language() or "en").startswith("en"):
        return text
    if isinstance(text, Said) and text.values:
        return _fill(text.pattern, text.values)
    if isinstance(text, Said):
        return gettext(text.pattern)
    if month := MONTH.fullmatch(text):
        return f"{gettext(month[1])} {month[2]}"
    # A form writes a field's name with a capital letter; the model has it without.
    for form in (text, text[0].lower() + text[1:], _known.get(text, text)):
        if (found := gettext(form)) != form:
            return found
    for pattern, made in _stored:
        if match := made.fullmatch(text):
            return _fill(pattern, match.groupdict())
    return text


def _fill(pattern, values) -> str:
    ours = {
        name: t(value) if name in OURS or isinstance(value, Said) else value
        for name, value in values.items()
    }
    return gettext(pattern) % ours
