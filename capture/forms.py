import re
from datetime import date

from django import forms
from django.utils.timezone import localdate

from .models import ITEM_CHOICES, ITEMS, UNIT_CHOICES, ActivityRecord, Installation, Process

FIRST_MONTH = date(2026, 1, 1)  # CBAM's definitive phase starts here


def months() -> list[date]:
    """Every month that can be reported, newest first."""
    today, found = localdate(), []
    year, month = FIRST_MONTH.year, FIRST_MONTH.month
    while (year, month) <= (today.year, today.month):
        found.append(date(year, month, 1))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return found[::-1]


class QuantityField(forms.DecimalField):
    """Accepts 41200.5, 41,200.5 and 1,41,200.5. Anything that could be read two ways, like
    41,20, is refused rather than guessed."""

    widget = forms.TextInput(attrs={"inputmode": "decimal", "autocomplete": "off"})
    number = re.compile(r"(\d+|\d{1,3}(,\d{2,3})*,\d{3})(\.\d+)?")

    def to_python(self, value):
        if isinstance(value, str) and value.strip():
            if not self.number.fullmatch(value.strip()):
                raise forms.ValidationError("Write the number like 41200.5 or 41,200.5.")
            value = value.replace(",", "")
        return super().to_python(value)

    def prepare_value(self, value):
        # Show a stored 41200.000000 as 41200, and what someone typed as they typed it.
        return value if isinstance(value, str) or value is None else f"{value.normalize():f}"


class EntryForm(forms.ModelForm):
    """One number. Pass the `versions` of the document it comes from, newest first; with none
    it is a manual entry, which must be explained and signed."""

    month = forms.TypedChoiceField(
        coerce=date.fromisoformat, help_text="When it was used or made, not when it was billed."
    )
    quantity = QuantityField(max_digits=18, decimal_places=6, min_value=0)
    signed = forms.BooleanField(
        label="I confirm this number is right and can show where it came from."
    )

    class Meta:
        model = ActivityRecord
        fields = ["item", "quantity", "unit", "month", "process", "note"]
        labels = {"item": "What is it?", "process": "Used or made in"}

    def __init__(self, *args, versions=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.versions = list(versions)
        self.item_units = {key: i.units for key, i in ITEMS.items()}
        self.fields["month"].choices = [
            ("", "Choose a month"),
            *((m.isoformat(), f"{m:%B %Y}") for m in months()),
        ]
        self.fields["item"].choices = [("", "Choose an item"), *ITEM_CHOICES]
        self.fields["unit"].choices = [("", "Choose"), *UNIT_CHOICES]
        self.fields["process"].empty_label = "Choose a process"
        processes = self.fields["process"].queryset = Process.objects.all()  # limited by RLS
        if len(processes) == 1:
            self.fields["process"].initial = processes[0]
        note = self.fields["note"]
        if self.versions:
            del self.fields["signed"]
            note.label = "Note (optional)"
            note.help_text = (
                "If you used less than the document shows, enter what was used and explain here."
            )
        else:
            note.label = "Where does this number come from?"
            note.help_text = "For example: main meter reading on 31 October, kept in the log book."
            note.required = True

    def clean(self):
        data = super().clean()
        item, unit = data.get("item"), data.get("unit")
        if item and unit and unit not in ITEMS[item].units:
            self.add_error(
                "unit", f"{ITEMS[item].label} is measured in {' or '.join(ITEMS[item].units)}."
            )
        if item and data.get("process") and data.get("month"):
            same = ActivityRecord.objects.filter(
                process=data["process"], month=data["month"], item=item
            ).exclude(pk=self.instance.pk)
            if self.versions:
                same = same.filter(document__in=self.versions)
            else:
                same = same.filter(document=None)
            if same.exists():
                self.add_error(None, self.duplicate_message(data))
        return data

    def duplicate_message(self, data) -> str:
        what = f"{ITEMS[data['item']].label.lower()} for {data['process']} in {data['month']:%B %Y}"
        if self.versions:
            return f"This document already has {what}. Edit that entry instead."
        return f"There is already a manual entry of {what}. Edit that entry instead."


class InstallationForm(forms.ModelForm):
    class Meta:
        model = Installation
        fields = ["name", "address"]
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}


class CnCodesField(forms.CharField):
    widget = forms.Textarea(attrs={"rows": 3})

    def to_python(self, value):
        codes = [re.sub(r"\s", "", c) for c in re.split(r"[,;\n]", super().to_python(value))]
        codes = list(dict.fromkeys(c for c in codes if c))
        for c in codes:
            if not re.fullmatch(r"[0-9]{8}", c):
                raise forms.ValidationError(f"{c} isn't a CN code. Use all 8 digits: 7207 11 14.")
            if not c.startswith(("72", "73", "2601")):
                raise forms.ValidationError(
                    f"{c} isn't iron or steel. Smeltmark covers codes that start with 72, 73 or "
                    "2601 for now."
                )
        return codes

    def prepare_value(self, value):
        return "\n".join(value) if isinstance(value, list) else value


class ProcessForm(forms.ModelForm):
    cn_codes = CnCodesField(
        label="CN codes of what it makes",
        help_text="8 digits, one per line. Your EU buyer or customs agent has them.",
    )

    class Meta:
        model = Process
        fields = ["name", "route", "cn_codes"]
        help_texts = {"name": "What your plant calls it, such as Melting or Rolling."}

    def clean_name(self):
        name = self.cleaned_data["name"]
        same = Process.objects.filter(name__iexact=name).exclude(pk=self.instance.pk).first()
        if same:
            raise forms.ValidationError(f"There is already a process called {same}.")
        return name
