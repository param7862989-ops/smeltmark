import re
from datetime import date

from django import forms
from django.db.models import Q
from django.urls import reverse
from django.utils.html import format_html
from django.utils.timezone import localdate

from .countries import COUNTRIES
from .models import (
    ALLOYS,
    COAL_TYPES,
    ITEM_CHOICES,
    ITEMS,
    UNIT_CHOICES,
    ActivityRecord,
    Installation,
    Process,
    SuppliedGood,
    SupplierFigures,
)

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
    # A supplied good or one of our own processes; only asked for what brings emissions with it.
    maker = forms.ChoiceField(label="Who made it?", required=False)
    carbon = QuantityField(
        label="Carbon content, in %",
        max_digits=5,
        decimal_places=3,
        min_value=0,
        max_value=10,
        required=False,
        help_text="It is on the supplier's test certificate. An alloy that is melted needs it.",
        error_messages={"max_value": "No steelmaking alloy has more than 10%% carbon."},
    )
    signed = forms.BooleanField(
        label="I confirm this number is right and can show where it came from."
    )

    class Meta:
        model = ActivityRecord
        fields = ["item", "quantity", "unit", "carbon", "month", "process", "note"]
        labels = {"item": "What is it?", "process": "Used or made in"}

    def __init__(self, *args, versions=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.versions = list(versions)
        self.alloys = list(ALLOYS)  # for the page's script
        self.item_units = {key: i.units for key, i in ITEMS.items()}
        self.fields["month"].choices = [
            ("", "Choose a month"),
            *((m.isoformat(), f"{m:%B %Y}") for m in months()),
        ]
        self.fields["item"].choices = [
            ("", "Choose an item"),
            *((group, [c for c in items if c[0] != "coal"]) for group, items in ITEM_CHOICES),
        ]
        self.fields["unit"].choices = [("", "Choose"), *UNIT_CHOICES]
        self.fields["process"].empty_label = "Choose a process"
        processes = self.fields["process"].queryset = Process.objects.all()  # limited by RLS
        if len(processes) == 1:
            self.fields["process"].initial = processes[0]
        self._add_makers(processes)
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

    def _add_makers(self, processes):
        self.goods = {f"good:{g.pk}": g for g in SuppliedGood.objects.all()}
        self.own = {f"process:{p.pk}": p for p in processes}
        bought = [(k, f"{g.made_by} ({g.cn_code_display})") for k, g in self.goods.items()]
        own = [(k, str(p)) for k, p in self.own.items()]
        self.fields["maker"].choices = [
            ("", "Choose who made it"),
            *([("Bought from", bought)] if bought else []),
            *([("Made in this plant", own)] if own else []),
        ]
        self.fields["maker"].help_text = format_html(
            'Not in the list? <a href="{}">Add it under Suppliers</a>', reverse("suppliers")
        )
        # For the page's script: which items ask for a maker, and which maker makes what.
        self.makers = {
            "items": [key for key, i in ITEMS.items() if i.cn],
            "goods": {key: g.item for key, g in self.goods.items()},
        }
        if self.instance.good_id:
            self.initial["maker"] = f"good:{self.instance.good_id}"
        elif self.instance.made_in_id:
            self.initial["maker"] = f"process:{self.instance.made_in_id}"

    def _clean_maker(self, data, item):
        """Set the maker on the entry, or None if this item doesn't have one."""
        maker = data.get("maker") if item and ITEMS[item].cn else None
        good, made_in = self.goods.get(maker), self.own.get(maker)
        if good and good.item != item:
            self.add_error("maker", f"{good.made_by} is listed under {good.get_item_display()}.")
        if made_in and made_in == data.get("process"):
            self.add_error("maker", "This process used it. Choose the one that made it.")
        self.instance.good, self.instance.made_in = good, made_in

    def clean(self):
        data = super().clean()
        item, unit = data.get("item"), data.get("unit")
        self._clean_maker(data, item)
        if item not in ALLOYS:
            data["carbon"] = None
        if item and unit and unit not in ITEMS[item].units:
            self.add_error(
                "unit", f"{ITEMS[item].label} is measured in {' or '.join(ITEMS[item].units)}."
            )
        if item and data.get("process") and data.get("month"):
            good, made_in = self.instance.good, self.instance.made_in
            same = ActivityRecord.objects.filter(
                process=data["process"],
                month=data["month"],
                # Coal recorded without its type is the same coal, not more of it.
                item__in=(item, "coal") if item in COAL_TYPES else (item,),
            ).exclude(pk=self.instance.pk)
            if good or made_in:  # another maker's is a different number; one with no maker isn't
                same = same.filter(Q(good=good, made_in=made_in) | Q(good=None, made_in=None))
            if self.versions:
                same = same.filter(document__in=self.versions)
            else:
                same = same.filter(document=None)
            if found := same.first():
                self.add_error(None, self.duplicate_message(data | {"item": found.item}))
        return data

    def duplicate_message(self, data) -> str:
        what = f"{ITEMS[data['item']].label.lower()} for {data['process']} in {data['month']:%B %Y}"
        if self.instance.good:
            what += f" from {self.instance.good.made_by}"
        if self.versions:
            return f"This document already has {what}. Edit that entry instead."
        return f"There is already a manual entry of {what}. Edit that entry instead."


class InstallationForm(forms.ModelForm):
    class Meta:
        model = Installation
        fields = ["name", "address"]
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}


def read_cn(text: str) -> str:
    code = re.sub(r"\s", "", text)
    if not re.fullmatch(r"[0-9]{8}", code):
        raise forms.ValidationError(
            f"{text.strip()} isn't a CN code. Use all 8 digits: 7207 11 14."
        )
    return code


class CnCodesField(forms.CharField):
    widget = forms.Textarea(attrs={"rows": 3})

    def to_python(self, value):
        parts = [c for c in re.split(r"[,;\n]", super().to_python(value)) if c.strip()]
        codes = list(dict.fromkeys(read_cn(c) for c in parts))
        for c in codes:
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


class SuppliedGoodForm(forms.ModelForm):
    cn_code = forms.CharField(
        label="CN code",
        help_text="8 digits. The first 6 are the same as the HSN code on the invoice. "
        "The maker or your customs agent can give you all 8.",
    )

    class Meta:
        model = SuppliedGood
        fields = ["item", "cn_code", "maker", "plant", "country"]
        help_texts = {
            "maker": "The company that makes it, not the trader who sells it.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        items = self.fields["item"].choices
        self.fields["item"].choices = [("", "Choose an item"), *(c for c in items if c[0])]
        self.fields["country"].choices = [("", "Choose a country"), ("IN", "India"), *COUNTRIES]

    def clean_cn_code(self):
        return read_cn(self.cleaned_data["cn_code"])

    def clean_item(self):
        item = self.cleaned_data["item"]
        used = self.instance.entries.exists() or self.instance.figures.exists()
        if used and item != self.instance.item:
            raise forms.ValidationError(
                "Numbers are recorded against this, so it can't become something else. "
                "Add a new one instead."
            )
        return item

    def clean(self):
        data = super().clean()
        item, code = data.get("item"), data.get("cn_code")
        if item and code and not code.startswith(ITEMS[item].cn):
            starts = " or ".join(ITEMS[item].cn)
            message = f"CN codes for {ITEMS[item].label.lower()} start with {starts}."
            if item == "ferro_alloys":
                message += " Other alloys carry no CBAM emissions, so they don't belong here."
            self.add_error("cn_code", message)
        same = SuppliedGood.objects.filter(
            cn_code=code,
            maker__iexact=data.get("maker", ""),
            plant__iexact=data.get("plant", ""),
        ).exclude(pk=self.instance.pk)
        if same.exists():
            self.add_error(None, f"{same[0]} is already in the list.")
        return data


class FiguresForm(forms.ModelForm):
    """One supplier's emissions for one year, as its verification report states them."""

    year = forms.TypedChoiceField(label="Year the report covers", coerce=int)
    direct = QuantityField(
        label="Direct emissions, in tonnes of CO2e per tonne",
        max_digits=12,
        decimal_places=6,
        min_value=0,
    )
    indirect = QuantityField(
        label="Indirect emissions, in tonnes of CO2e per tonne (optional)",
        max_digits=12,
        decimal_places=6,
        min_value=0,
        required=False,
        help_text="From the electricity they used. Leave it empty if the report doesn't give it.",
    )
    accredited = forms.BooleanField(
        label="This report is from a verifier accredited for CBAM, and it covers this good for "
        "the whole year.",
    )

    class Meta:
        model = SupplierFigures
        fields = ["good", "year", "direct", "indirect", "verifier", "registry_id"]
        labels = {
            "good": "Which good is it for?",
            "verifier": "Who verified it?",
            "registry_id": "Their plant's number in the CBAM Registry (optional)",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        good = self.fields["good"]
        good.queryset = SuppliedGood.objects.all()  # limited by RLS
        good.empty_label = "Choose a good"
        good.label_from_instance = lambda g: f"{g} ({g.cn_code_display})"
        years = range(localdate().year, FIRST_MONTH.year - 1, -1)
        self.fields["year"].choices = [("", "Choose a year"), *((y, y) for y in years)]

    def _tonnes(self, name):
        value = self.cleaned_data[name]
        if value is not None and value > 100:
            raise forms.ValidationError(
                "That is too high for tonnes of CO2e per tonne. Check whether the report uses kg."
            )
        return value

    def clean_direct(self):
        return self._tonnes("direct")

    def clean_indirect(self):
        return self._tonnes("indirect")

    def clean(self):
        data = super().clean()
        if data.get("good") and data.get("year"):
            same = SupplierFigures.objects.filter(good=data["good"], year=data["year"])
            if same.exclude(pk=self.instance.pk).exists():
                self.add_error(None, self.duplicate_message(data))
        return data

    def duplicate_message(self, data) -> str:
        return (
            f"There are already figures for {data['good']} in {data['year']}. Edit those instead."
        )
