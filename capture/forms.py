import re
from datetime import date, timedelta
from decimal import Decimal

from django import forms
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.timezone import localdate
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from cbam_engine.goods import category
from core.words import join, say, t

from .countries import COUNTRIES
from .models import (
    ALLOYS,
    COAL_TYPES,
    ITEM_CHOICES,
    ITEMS,
    UNIT_CHOICES,
    ActivityRecord,
    CarbonReading,
    EmissionsReport,
    EvidenceBinder,
    GoodDetails,
    Installation,
    Meter,
    PlanDetails,
    Process,
    ShareLink,
    StreamMethod,
    SuppliedGood,
    SupplierFigures,
    YearDetails,
    format_cn,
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
                raise forms.ValidationError(say("Write the number like 41200.5 or 41,200.5."))
            value = value.replace(",", "")
        return super().to_python(value)

    def prepare_value(self, value):
        # Show a stored 41200.000000 as 41200, and what someone typed as they typed it.
        return value if isinstance(value, str) or value is None else f"{value.normalize():f}"


class EntryForm(forms.ModelForm):
    """One number. Pass the `versions` of the document it comes from, newest first; with none
    it is a manual entry, which must be explained and signed."""

    month = forms.TypedChoiceField(
        coerce=date.fromisoformat,
        help_text=say("When it was used or made, not when it was billed."),
    )
    quantity = QuantityField(max_digits=18, decimal_places=6, min_value=0)
    # A supplied good or one of our own processes; only asked for what brings emissions with it.
    maker = forms.ChoiceField(label=say("Who made it?"), required=False)
    carbon = QuantityField(
        label=say("Carbon content, in %"),
        max_digits=5,
        decimal_places=3,
        min_value=0,
        max_value=10,
        required=False,
        help_text=say(
            "It is on the supplier's test certificate. An alloy that is melted needs it."
        ),
        error_messages={"max_value": _("No steelmaking alloy has more than 10%% carbon.")},
    )
    # Which good it is, if the process makes several; with one, there is nothing to ask.
    cn_code = forms.ChoiceField(label=say("Which CN code is this steel?"), required=False)
    signed = forms.BooleanField(
        label=say("I confirm this number is right and can show where it came from.")
    )

    class Meta:
        model = ActivityRecord
        fields = ["item", "quantity", "unit", "carbon", "month", "process", "cn_code", "note"]
        labels = {"item": say("What is it?"), "process": say("Used or made in")}

    def __init__(self, *args, versions=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.versions = list(versions)
        self.alloys = list(ALLOYS)  # for the page's script
        self.item_units = {key: i.units for key, i in ITEMS.items()}
        self.fields["month"].choices = [
            ("", say("Choose a month")),
            *((m.isoformat(), f"{m:%B %Y}") for m in months()),
        ]
        self.fields["item"].choices = [
            ("", say("Choose an item")),
            *((group, [c for c in items if c[0] != "coal"]) for group, items in ITEM_CHOICES),
        ]
        self.fields["unit"].choices = [("", say("Choose")), *UNIT_CHOICES]
        self.fields["process"].empty_label = t(say("Choose a process"))
        processes = self.fields["process"].queryset = Process.objects.all()  # limited by RLS
        if len(processes) == 1:
            self.fields["process"].initial = processes[0]
        self._add_makers(processes)
        self.goods_made = {str(p.pk): p.cn_codes for p in processes}  # for the page's script
        self.fields["cn_code"].choices = [
            ("", say("Choose a CN code")),
            *((c, format_cn(c)) for c in sorted({c for p in processes for c in p.cn_codes})),
        ]
        note = self.fields["note"]
        if self.versions:
            del self.fields["signed"]
            note.label = say("Note (optional)")
            note.help_text = say(
                "If you used less than the document shows, enter what was used and explain here."
            )
        else:
            note.label = say("Where does this number come from?")
            note.help_text = say(
                "For example: main meter reading on 31 October, kept in the log book."
            )
            note.required = True

    def _add_makers(self, processes):
        self.goods = {f"good:{g.pk}": g for g in SuppliedGood.objects.all()}
        self.own = {f"process:{p.pk}": p for p in processes}
        bought = [(k, f"{g.made_by} ({g.cn_code_display})") for k, g in self.goods.items()]
        own = [(k, str(p)) for k, p in self.own.items()]
        self.fields["maker"].choices = [
            ("", say("Choose who made it")),
            *([(say("Bought from"), bought)] if bought else []),
            *([(say("Made in this plant"), own)] if own else []),
        ]
        self.fields["maker"].help_text = format_html(
            gettext('Not in the list? <a href="{}">Add it under Suppliers</a>'),
            reverse("suppliers"),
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
            self.add_error(
                "maker",
                say(
                    "%(made_by)s is listed under %(item)s.",
                    made_by=good.made_by,
                    item=good.get_item_display(),
                ),
            )
        if made_in and made_in == data.get("process"):
            self.add_error("maker", say("This process used it. Choose the one that made it."))
        self.instance.good, self.instance.made_in = good, made_in

    def _clean_code(self, data, item):
        process, code = data.get("process"), data.get("cn_code")
        if item != "output" or not process or len(process.cn_codes) == 1:
            data["cn_code"] = ""
        elif code and code not in process.cn_codes:
            self.add_error(
                "cn_code",
                say("%(process)s doesn't make %(code)s.", process=process, code=format_cn(code)),
            )
        elif not code and data.get("quantity"):
            self.add_error(
                "cn_code",
                say("%(process)s makes several. Choose which one this is.", process=process),
            )

    def clean(self):
        data = super().clean()
        item, unit = data.get("item"), data.get("unit")
        self._clean_maker(data, item)
        self._clean_code(data, item)
        if item not in ALLOYS:
            data["carbon"] = None
        if item and unit and unit not in ITEMS[item].units:
            self.add_error(
                "unit",
                say(
                    "%(item)s is measured in %(units)s.",
                    item=ITEMS[item].label,
                    units=join(ITEMS[item].units, "%(a)s or %(b)s"),
                ),
            )
        if item and data.get("process") and data.get("month"):
            good, made_in = self.instance.good, self.instance.made_in
            same = ActivityRecord.objects.filter(
                process=data["process"],
                month=data["month"],
                # Coal recorded without its type is the same coal, not more of it.
                item__in=(item, "coal") if item in COAL_TYPES else (item,),
            ).exclude(pk=self.instance.pk)
            if code := data.get("cn_code"):  # another good's is a different number
                same = same.filter(cn_code__in=(code, ""))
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
        what = say(
            "%(item)s for %(process)s in %(month)s",
            item=say(ITEMS[data["item"]].label).lower(),
            process=data["process"],
            month=f"{data['month']:%B %Y}",
        )
        if self.instance.good:
            what = say("%(what)s from %(maker)s", what=what, maker=self.instance.good.made_by)
        if self.versions:
            return say("This document already has %(what)s. Edit that entry instead.", what=what)
        return say(
            "There is already a manual entry of %(what)s. Edit that entry instead.", what=what
        )


def in_english(text: str) -> str:
    """The report and the monitoring plan must be in English: (EU) 2025/2547, Articles 10(4) and
    5(6)."""
    if any(c.isalpha() and c > "\u024f" for c in text):
        raise forms.ValidationError(
            say("Write this in English letters. The EU wants it in English.")
        )
    return text


class CarbonForm(forms.ModelForm):
    """One sample on a laboratory's report. Pass the `versions` of the report, newest first."""

    DUPLICATE = say("This report already has that sample. Edit that reading instead.")

    material = forms.ChoiceField(label=say("What was analysed?"))
    carbon = QuantityField(
        label=say("Carbon, in %"),
        max_digits=6,
        decimal_places=4,
        min_value=0,
        max_value=7,
        help_text=say("By weight, as the report prints it: 0.22 for 0.22%."),
        error_messages={"max_value": _("No iron or steel has more than 7%% carbon.")},
    )
    first = forms.TypedChoiceField(
        label=say("First month the sample stands for"), coerce=date.fromisoformat
    )
    last = forms.TypedChoiceField(
        label=say("Last month it stands for"),
        coerce=date.fromisoformat,
        help_text=say("Only the months whose steel or material the sample was taken from."),
    )
    complete = forms.BooleanField(
        label=say(
            "The sample represents what was made or used in those months, and every analysis "
            "made of it is being entered, not only the good ones."
        ),
    )

    class Meta:
        model = CarbonReading
        fields = [
            "sample",
            "carbon",
            "first",
            "last",
            "lab",
            "lab_type",
            "accreditation",
            "reason",
            "method",
        ]
        labels = {
            "lab": say("Laboratory"),
            "lab_type": say("What kind of laboratory is it?"),
            "accreditation": say("Its accreditation number, if it is accredited"),
            "reason": say("If it isn't, why couldn't you use one that is?"),
            "method": say("Test method"),
        }
        help_texts = {
            "lab_type": say(
                "Your own spectrometer doesn't count, unless your laboratory is "
                "accredited to ISO/IEC 17025. Independent means you don't own or control it."
            ),
            "accreditation": say("For example: TC-1234."),
            "reason": say(
                "For example: the nearest one is 400 km away and its price is out of "
                "proportion. Your verifier will ask for proof of this, and that the "
                "laboratory is competent."
            ),
            "method": say("The standard printed on the report, such as ISO 15350 or IS 228."),
        }

    field_order = ["material"]

    def __init__(self, *args, versions=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.versions = list(versions)
        labels = dict(CarbonReading._meta.get_field("item").choices)
        self.materials = {}
        groups = []
        for p in Process.objects.all():  # limited by RLS
            mine = {f"{p.pk}:{item}": (p, item) for item in p.carbon_items}
            self.materials |= mine
            names = [
                (k, say("%(item)s (%(process)s)", item=labels[item], process=p))
                for k, (_, item) in mine.items()
            ]
            groups += [(str(p), names)] if names else []
        self.fields["material"].choices = [("", say("Choose")), *groups]
        if not self.instance._state.adding:
            self.initial["material"] = self.instance.material
        choices = [("", say("Choose a month")), *((m.isoformat(), f"{m:%B %Y}") for m in months())]
        self.fields["first"].choices = self.fields["last"].choices = choices
        self.fields["lab_type"].choices = [("", say("Choose")), *CarbonReading.Lab.choices]

    def clean_lab(self):
        return in_english(self.cleaned_data["lab"])

    def clean_reason(self):
        return in_english(self.cleaned_data["reason"])

    def clean_method(self):
        return in_english(self.cleaned_data["method"])

    def clean(self):
        data = super().clean()
        if data.get("material"):
            self.instance.process, self.instance.item = self.materials[data["material"]]
        if data.get("first") and data.get("last") and data["first"] > data["last"]:
            self.add_error("last", say("This is before the first month."))
        if data.get("lab_type") == CarbonReading.Lab.ACCREDITED:
            data["reason"] = ""
            if not data.get("accreditation"):
                self.add_error("accreditation", say("It is on the laboratory's report. Enter it."))
        elif data.get("lab_type"):
            data["accreditation"] = ""
            if not data.get("reason") and "reason" not in self.errors:
                self.add_error("reason", say("The EU accepts this laboratory only with a reason."))
        if data.get("material") and data.get("sample"):
            same = CarbonReading.objects.filter(
                document__in=self.versions,
                process=self.instance.process,
                item=self.instance.item,
                sample__iexact=data["sample"],
            )
            if same.exclude(pk=self.instance.pk).exists():
                self.add_error("sample", self.DUPLICATE)
        return data


class InstallationForm(forms.ModelForm):
    # Six decimals: (EU) 2023/956, Article 10(2)(b), and the template of the verification report.
    coordinates = forms.CharField(
        label=say("Coordinates of the main chimney or furnace"),
        required=False,
        help_text=say(
            "Latitude, then longitude, with 6 decimals: 21.764468, 72.151930. In Google "
            "Maps, press and hold the spot and copy the numbers."
        ),
    )

    class Meta:
        model = Installation
        fields = [
            "name",
            "address",
            "coordinates",
            "unlocode",
            "registry_id",
            "operator_registration",
            "operator_address",
            *Installation.EU_FILE,
        ]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 3}),
            "operator_address": forms.Textarea(attrs={"rows": 3}),
            "unlocode": forms.TextInput(attrs={"maxlength": 6}),
        }
        help_texts = {
            "address": say("In English, as it should stand in the emissions report."),
            "unlocode": say(
                "The United Nations code of the plant's place, such as INBHU for "
                "Bhavnagar. If yours isn't in the UN's list, use the nearest place that is."
            ),
            "registry_id": say("The number the EU gave this plant, if you registered it."),
            "operator_registration": say(
                "The company's CIN, or its Udyam number if it has no CIN."
            ),
            "operator_address": say(
                "The company's registered office, in English. It may be the same as the plant's."
            ),
            "operator_registry_id": say(
                "Only if the company is registered. It starts with the country's code."
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["coordinates"] = self.instance.coordinates
        if self.instance._state.adding:  # setting up a plant is long enough without these
            for name in Installation.EU_FILE:
                del self.fields[name]
        self.fields["unlocode"].max_length = None
        self.fields["unlocode"].validators = []  # checked below, after taking out the space

    def main(self):
        return [field for field in self if field.name not in Installation.EU_FILE]

    def eu_file(self):
        return [field for field in self if field.name in Installation.EU_FILE]

    def clean(self):
        data = super().clean()
        for name in Installation.EU_FILE:
            try:
                in_english(data.get(name) or "")
            except forms.ValidationError as problem:
                self.add_error(name, problem)
        country, number = data.get("operator_country"), data.get("operator_registry_id")
        if country and number and not number.upper().startswith(country):
            self.add_error(
                "operator_registry_id", say("It has to start with %(country)s.", country=country)
            )
        return data

    def clean_address(self):
        return in_english(self.cleaned_data["address"])

    def clean_operator_address(self):
        return in_english(self.cleaned_data["operator_address"])

    def clean_unlocode(self):
        code = re.sub(r"\s", "", self.cleaned_data["unlocode"]).upper()
        if code and not re.fullmatch(r"IN[A-Z2-9]{3}", code):
            raise forms.ValidationError(
                say("A code in India is IN and three more characters: INBHU.")
            )
        return code

    def clean_coordinates(self):
        text = self.cleaned_data["coordinates"].strip()
        self.instance.latitude = self.instance.longitude = None
        if not text:
            return text
        match = re.fullmatch(r"(\d{1,2}\.\d{6,20})[,\s]+(\d{1,3}\.\d{6,20})", text)
        if not match:
            raise forms.ValidationError(
                say("Write two numbers with at least 6 decimals each: 21.764468, 72.151930.")
            )
        latitude, longitude = (Decimal(n).quantize(Decimal("1E-6")) for n in match.groups())
        if not (6 <= latitude <= 38 and 68 <= longitude <= 98):
            raise forms.ValidationError(say("That isn't in India. Put the latitude first."))
        self.instance.latitude, self.instance.longitude = latitude, longitude
        return text


def read_cn(text: str) -> str:
    code = re.sub(r"\s", "", text)
    if not re.fullmatch(r"[0-9]{8}", code):
        raise forms.ValidationError(
            say("%(text)s isn't a CN code. Use all 8 digits: 7207 11 14.", text=text.strip())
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
                    say(
                        "%(code)s isn't iron or steel. Smeltmark covers codes that start with 72, 73 or 2601 for now.",
                        code=c,
                    )
                )
        return codes

    def prepare_value(self, value):
        return "\n".join(value) if isinstance(value, list) else value


class ProcessForm(forms.ModelForm):
    cn_codes = CnCodesField(
        label=say("CN codes of what it makes"),
        help_text=say("8 digits, one per line. Your EU buyer or customs agent has them."),
    )

    class Meta:
        model = Process
        fields = ["name", "route", "cn_codes"]
        help_texts = {"name": say("What your plant calls it, such as Melting or Rolling.")}

    def clean_name(self):
        name = self.cleaned_data["name"]
        same = Process.objects.filter(name__iexact=name).exclude(pk=self.instance.pk).first()
        if same:
            raise forms.ValidationError(
                say("There is already a process called %(same)s.", same=same)
            )
        return name


class SuppliedGoodForm(forms.ModelForm):
    cn_code = forms.CharField(
        label=say("CN code"),
        help_text=say(
            "8 digits. The first 6 are the same as the HSN code on the invoice. "
            "The maker or your customs agent can give you all 8."
        ),
    )

    class Meta:
        model = SuppliedGood
        fields = ["item", "cn_code", "maker", "plant", "country"]
        help_texts = {
            "maker": say("The company that makes it, not the trader who sells it."),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        items = self.fields["item"].choices
        self.fields["item"].choices = [("", say("Choose an item")), *(c for c in items if c[0])]
        self.fields["country"].choices = [
            ("", say("Choose a country")),
            ("IN", say("India")),
            *COUNTRIES,
        ]

    def clean_cn_code(self):
        return read_cn(self.cleaned_data["cn_code"])

    def clean_item(self):
        item = self.cleaned_data["item"]
        used = self.instance.entries.exists() or self.instance.figures.exists()
        if used and item != self.instance.item:
            raise forms.ValidationError(
                say(
                    "Numbers are recorded against this, so it can't become something else. "
                    "Add a new one instead."
                )
            )
        return item

    def clean(self):
        data = super().clean()
        item, code = data.get("item"), data.get("cn_code")
        if item and code and not code.startswith(ITEMS[item].cn):
            starts = join(ITEMS[item].cn, "%(a)s or %(b)s")
            what = say(ITEMS[item].label).lower()
            message = say("CN codes for %(item)s start with %(starts)s.", item=what, starts=starts)
            self.add_error("cn_code", message)
            if item == "ferro_alloys":
                more = say("Other alloys carry no CBAM emissions, so they don't belong here.")
                self.add_error("cn_code", more)
        same = SuppliedGood.objects.filter(
            cn_code=code,
            maker__iexact=data.get("maker", ""),
            plant__iexact=data.get("plant", ""),
        ).exclude(pk=self.instance.pk)
        if same.exists():
            self.add_error(None, say("%(same)s is already in the list.", same=same[0]))
        return data


class FiguresForm(forms.ModelForm):
    """One supplier's emissions for one year, as its verification report states them."""

    year = forms.TypedChoiceField(label=say("Year the report covers"), coerce=int)
    direct = QuantityField(
        label=say("Direct emissions, in tonnes of CO2e per tonne"),
        max_digits=12,
        decimal_places=6,
        min_value=0,
    )
    indirect = QuantityField(
        label=say("Indirect emissions, in tonnes of CO2e per tonne (optional)"),
        max_digits=12,
        decimal_places=6,
        min_value=0,
        required=False,
        help_text=say(
            "From the electricity they used. Leave it empty if the report doesn't give it."
        ),
    )
    free_allocation = QuantityField(
        label=say("Specific embedded free allocation, in tonnes of CO2e per tonne (optional)"),
        max_digits=12,
        decimal_places=6,
        min_value=0,
        required=False,
        help_text=say(
            "Newer reports give it beside the emissions. It lowers what your EU buyer pays. "
            "Without it, the EU's standard value is used."
        ),
    )
    accredited = forms.BooleanField(
        label=say(
            "This report is from a verifier accredited for CBAM, and it covers this good for "
            "the whole year."
        ),
    )

    class Meta:
        model = SupplierFigures
        fields = [
            "good",
            "year",
            "direct",
            "indirect",
            "free_allocation",
            "verifier",
            "registry_id",
        ]
        labels = {
            "good": say("Which good is it for?"),
            "verifier": say("Who verified it?"),
            "registry_id": say("Their plant's number in the CBAM Registry (optional)"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        good = self.fields["good"]
        good.queryset = SuppliedGood.objects.all()  # limited by RLS
        good.empty_label = t(say("Choose a good"))
        good.label_from_instance = lambda g: t(
            say("%(good)s (%(code)s)", good=g, code=g.cn_code_display)
        )
        years = range(localdate().year, FIRST_MONTH.year - 1, -1)
        self.fields["year"].choices = [("", say("Choose a year")), *((y, y) for y in years)]

    def _tonnes(self, name):
        value = self.cleaned_data[name]
        if value is not None and value > 100:
            raise forms.ValidationError(
                say(
                    "That is too high for tonnes of CO2e per tonne. Check whether the report uses kg."
                )
            )
        return value

    def clean_direct(self):
        return self._tonnes("direct")

    def clean_indirect(self):
        return self._tonnes("indirect")

    def clean_free_allocation(self):
        return self._tonnes("free_allocation")

    def clean(self):
        data = super().clean()
        if data.get("good") and data.get("year"):
            same = SupplierFigures.objects.filter(good=data["good"], year=data["year"])
            if same.exclude(pk=self.instance.pk).exists():
                self.add_error(None, self.duplicate_message(data))
        return data

    def duplicate_message(self, data) -> str:
        return say(
            "There are already figures for %(good)s in %(year)s. Edit those instead.",
            good=data["good"],
            year=data["year"],
        )


def ask_yes_or_no(form):
    """A question with no answer yet looks like one, not like a No."""
    for name, field in form.fields.items():
        if isinstance(field, forms.NullBooleanField):
            form.fields[name] = forms.TypedChoiceField(
                label=field.label,
                help_text=field.help_text,
                required=False,
                choices=[("", say("Choose")), ("False", say("No")), ("True", say("Yes"))],
                coerce=lambda value: value == "True",
                empty_value=None,
            )
            answer = getattr(form.instance, name)
            form.initial[name] = "" if answer is None else str(answer)


class YearDetailsForm(forms.ModelForm):
    """Can be saved half done. The report page says what is still missing."""

    own_power_mwh = QuantityField(
        label=say("Electricity made here in the year, in MWh"),
        max_digits=14,
        decimal_places=3,
        min_value=0,
        required=False,
        help_text=say(
            "Only if the plant makes its own. Add up the meter readings. Enter it in "
            "the monthly data too, as electricity of the process that used it."
        ),
    )

    class Meta:
        model = YearDetails
        fields = [
            "outside_cbam",
            "measured",
            "zero_rated",
            "heat",
            "waste_gas",
            "co2_transfer",
            "own_power",
            "own_power_mwh",
            "new_plant_months",
            "gaps",
        ]
        widgets = {"gaps": forms.Textarea(attrs={"rows": 4})}
        help_texts = {
            "measured": say("Pollution meters for dust or SO2 don't count."),
            "gaps": say(
                "Which numbers were missing or estimated, and how you filled them in. Estimates "
                "must be on the high side. If there were none, write None."
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        ask_yes_or_no(self)
        power = self.fields["own_power"]
        power.choices = [("", say("Choose")), *YearDetails.OwnPower.choices]
        self.fields["new_plant_months"].min_value = 1

    def clean_gaps(self):
        return in_english(self.cleaned_data["gaps"])

    def clean_new_plant_months(self):
        months = self.cleaned_data["new_plant_months"]
        if months is not None and not 1 <= months <= 12:
            raise forms.ValidationError(say("Enter 1 to 12 months."))
        return months

    def clean(self):
        data = super().clean()
        if data.get("own_power") in ("", YearDetails.OwnPower.NONE):
            data["own_power_mwh"] = None
        return data


def good_fields(cn_code: str) -> list[str]:
    """What the report asks about a good, by its CN code."""
    kind = category(cn_code)
    if kind is None:
        return []
    return [
        *kind.alloys,
        *(["pre_consumer"] if kind.scrap else []),
        *(["reducing_agent"] if kind.reducing_agent else []),
    ]


class GoodDetailsForm(forms.ModelForm):
    """Can be saved half done, too."""

    class Meta:
        model = GoodDetails
        fields = [
            "manganese",
            "chromium",
            "nickel",
            "other_alloys",
            "carbon",
            "pre_consumer",
            "reducing_agent",
        ]
        help_texts = {
            "other_alloys": say("Such as molybdenum, vanadium and copper. Not carbon."),
            "pre_consumer": say(
                "Scrap from factories that cut or shape steel, not from used goods."
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        asked = good_fields(self.instance.cn_code)
        for name in list(self.fields):
            if name not in asked:
                del self.fields[name]
            elif name != "reducing_agent":
                old = self.fields[name]
                self.fields[name] = QuantityField(
                    label=old.label[0].upper() + old.label[1:],
                    help_text=old.help_text,
                    max_digits=6,
                    decimal_places=3,
                    min_value=0,
                    max_value=100,
                    required=False,
                )
        if agent := self.fields.get("reducing_agent"):
            optional = category(self.instance.cn_code).reducing_agent == "known"
            agent.label = (
                say("Main reducing agent of the iron it was made from (optional)")
                if optional
                else say("Main reducing agent")
            )
            agent.help_text = say("What took the oxygen out of the iron ore.")
            agent.choices = [
                ("", say("Not known") if optional else say("Choose")),
                *GoodDetails.Agent.choices,
            ]

    def clean(self):
        data = super().clean()
        alloys = ("manganese", "chromium", "nickel", "other_alloys", "carbon")
        if sum(data.get(name) or 0 for name in alloys) > 100:
            self.add_error(None, say("Together these come to more than 100%."))
        return data


# --- the monitoring plan ----------------------------------------------------


class PlanForm(forms.ModelForm):
    """A form whose texts are printed in the monitoring plan, so they must be in English."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if type(field) is forms.CharField:
                field.validators.append(in_english)


class MeterForm(PlanForm):
    class Meta:
        model = Meter
        fields = ["name", "serial", "location", "error", "calibration"]
        widgets = {"calibration": forms.Textarea(attrs={"rows": 4})}
        help_texts = {
            "name": say("Such as Weighbridge, Crane scale or Gas meter."),
            "location": say(
                "So that a visitor could walk to it: At the main gate, left of the security cabin."
            ),
            "error": say(
                "From its certificate, such as 0.5% or 20 kg. Your verifier will ask for it."
            ),
            "calibration": say(
                "How often, by whom, and against what. For example: Checked before first "
                "use and stamped every year by the Legal Metrology department, with weights traceable "
                "to national standards. If it is a supplier's meter, say who looks after it."
            ),
        }


class ProcessPlanForm(PlanForm):
    """What the plan says about one process."""

    joint_codes = CnCodesField(
        label=say("If yes, its CN codes"),
        required=False,
        help_text=say("8 digits, one per line."),
    )

    class Meta:
        model = Process
        fields = ["description", "emission_sources", "joint", "joint_codes"]
        labels = {
            "joint": say("Does it also make iron or steel that it uses up itself?"),
        }
        widgets = {
            "description": forms.Textarea(attrs={"rows": 6}),
            "emission_sources": forms.Textarea(attrs={"rows": 4}),
        }
        help_texts = {
            "description": say(
                "The steps in order, from what goes in to what comes out, with the main "
                "machines and their size."
            ),
            "emission_sources": say(
                "One per line, such as: Induction furnace 1, 10 t, chimney 1. "
                "Include reheating furnaces, ladle heaters, dryers and generators. If nothing in it "
                "gives off CO2, write None."
            ),
            "joint": say(
                "For example billets that go straight into your own rolling mill, when melting "
                "and rolling are set up here as one process. The EU allows that only if none of it is "
                "sold or used in another process."
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        ask_yes_or_no(self)

    def clean_joint_codes(self):
        codes = self.cleaned_data["joint_codes"]
        for code in codes:
            if code in self.instance.cn_codes:
                raise forms.ValidationError(
                    say(
                        "%(code)s is what this process sells or passes on, so it doesn't belong here.",
                        code=format_cn(code),
                    )
                )
            if not category(code):
                raise forms.ValidationError(
                    say("CBAM doesn't cover CN %(code)s.", code=format_cn(code))
                )
        return codes

    def clean(self):
        data = super().clean()
        if not data.get("joint"):
            data["joint_codes"] = []
        elif not data.get("joint_codes") and "joint_codes" not in self.errors:
            self.add_error("joint_codes", say("Enter the CN code of what it makes and uses up."))
        return data


class MethodForm(PlanForm):
    """How the quantity of one fuel, material or product is found. Pass the `stream`; which of
    these questions matter depends on the answer to the first one."""

    class Meta:
        model = StreamMethod
        fields = [
            "source",
            "meter",
            "stock",
            "why",
            "justification",
            "split",
            "cross_check",
            "sampling",
        ]
        labels = {
            "source": say("Where does the quantity come from?"),
            "meter": say("Which meter or scale?"),
            "stock": say("How do you correct for stock?"),
            "why": say("Why don't you use your own meter or scale?"),
            "justification": say("Explain why, and what shows it"),
            "split": say("If another process shares this meter or bill: how do you divide it?"),
            "cross_check": say("What else can you compare it with? (optional)"),
            "sampling": say("Sampling plan, if a laboratory analyses its carbon"),
        }
        widgets = {
            "source": forms.RadioSelect,
            **{
                name: forms.Textarea(attrs={"rows": 3})
                for name in ("stock", "justification", "split", "cross_check")
            },
            "sampling": forms.Textarea(attrs={"rows": 5}),
        }
        help_texts = {
            "stock": say(
                "How you find what was lying in the yard on 1 January and 31 December, so that "
                "only what was used or made in the year counts."
            ),
            "why": say("Invoices count only if the seller is independent of your company."),
            "justification": say(
                "For example, quotes for a meter, or a calibration certificate of theirs."
            ),
            "split": say(
                "Such as by hours run, or by tonnes made. Leave it empty if nothing else shares it."
            ),
            "cross_check": say("A second source, such as the furnace log against the invoices."),
            "sampling": say(
                "Who takes the samples, where, how often and how much, how they are "
                "prepared, stored and sent, and by which standard."
            ),
        }

    def __init__(self, *args, stream, **kwargs):
        super().__init__(*args, **kwargs)
        self.stream = stream
        sources = StreamMethod.Source.choices
        if stream.item == "output":  # nobody else weighs what this plant makes
            sources = [c for c in sources if c[0] not in StreamMethod.NOT_OURS]
        self.fields["source"].choices = sources
        self.fields["why"].choices = [("", say("Choose")), *StreamMethod.Why.choices]
        meter = self.fields["meter"]
        meter.queryset = Meter.objects.all()  # limited by RLS
        meter.empty_label = t(say("Choose"))
        if stream.item not in stream.process.carbon_items:
            del self.fields["sampling"]

    def clean(self):
        data = super().clean()
        source, why = data.get("source"), data.get("why")
        if not source:
            return data

        def needs(name, wanted, message):
            if not wanted:
                data[name] = None if name == "meter" else ""
            elif not data.get(name) and name not in self.errors:
                self.add_error(name, message)

        bought = source == StreamMethod.Source.INVOICE
        needs(
            "meter",
            not bought,
            say("Choose one. If it isn't in the list, add it to the plan first."),
        )
        needs(
            "stock",
            source in StreamMethod.BATCHWISE,
            say("Deliveries aren't what was used in the year. Say how you correct for stock."),
        )
        needs(
            "why", source in StreamMethod.NOT_OURS, say("The EU allows this only for one of these.")
        )
        needs(
            "justification",
            source in StreamMethod.NOT_OURS
            and why in (StreamMethod.Why.COST, StreamMethod.Why.BETTER),
            say("The plan must give the reason."),
        )
        if self.stream.shared and not data.get("split") and "split" not in self.errors:
            self.add_error(
                "split", say("One document is used here and in another process. Say how.")
            )
        if self.stream.labs and not data.get("sampling") and "sampling" not in self.errors:
            self.add_error(
                "sampling", say("There are laboratory readings of it, so this is needed.")
            )
        return data


class PlanDetailsForm(PlanForm):
    """Can be saved half done. The plan page says what is still missing."""

    class Meta:
        model = PlanDetails
        fields = PlanDetails.TEXTS
        widgets = {name: forms.Textarea(attrs={"rows": 5}) for name in PlanDetails.TEXTS}
        help_texts = {
            "description": say(
                "From the raw material to the gate: what comes in, the main steps, and "
                "what is sold."
            ),
            "boundary": say(
                "Such as trucks and loaders, offices, or another firm on the same land. "
                "Write None if there is nothing. Vehicles that only move things aren't counted."
            ),
            "duties": say(
                "Who writes down the numbers, who enters them, and who checks them. The "
                "checker should be someone else. Add how they are trained."
            ),
            "risks": say(
                "Where a mistake could slip in between the meter and the final figure, how "
                "likely and how serious it is, and what you do about it."
            ),
            "reviews": say(
                "Who compares the numbers with the papers, and how often. Include a look, at "
                "least once a year, at whether a better way to measure is available."
            ),
            "corrections": say(
                "What you do when a meter fails, a bill is missing or a number is wrong. "
                "An estimate must be on the high side."
            ),
            "outsourced": say(
                "Such as laboratories, calibration firms or a consultant, and how you "
                "check their work. Write None if there are none."
            ),
            "systems": say(
                "Such as Tally, spreadsheets or weighbridge software that numbers pass "
                "through, and how you keep them correct and backed up. Smeltmark is described for "
                "you. Write None if there are none."
            ),
            "records": say(
                "Where the original bills and logs are, who keeps them, and for how long. The "
                "EU wants at least 6 years after the year they are for."
            ),
        }


class ShareForm(forms.Form):
    """Who gets a link, and to what. Call `save` with the company and who is sharing."""

    what = forms.ChoiceField(
        label=say("What to share"),
        help_text=say(
            "The binder shows everything you bought and made, so give it only to your "
            "verifier. The summary leaves that out."
        ),
    )
    name = forms.CharField(
        label=say("Who it is for"), max_length=100, help_text=say("One person's name.")
    )
    email = forms.EmailField(
        label=say("Their email"),
        help_text=say("They need a code we send here to open the link."),
    )
    days = forms.TypedChoiceField(
        label=say("How long it works"),
        coerce=int,
        choices=[(7, "7 days"), (30, "30 days"), (90, "90 days")],
        initial=30,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        binders = EvidenceBinder.objects.select_related("report")
        reports = EmissionsReport.objects.exclude(summary_file="")
        self.things = {f"binder-{b.id}": ShareLink(binder=b) for b in binders}
        self.things |= {f"report-{r.id}": ShareLink(report=r) for r in reports}

        def choices(kind):
            return [
                (key, say("%(link)s, draft", link=link) if link.draft else str(link))
                for key, link in self.things.items()
                if key.startswith(kind)
            ]

        groups = [
            (say("For your verifier"), choices("binder")),
            (say("For an EU buyer"), choices("report")),
        ]
        self.fields["what"].choices = [("", say("Choose one")), *(g for g in groups if g[1])]

    def save(self, org, user) -> ShareLink:
        data = self.cleaned_data
        link = self.things[data["what"]]
        link.organisation, link.made_by = org, user
        link.name, link.email = data["name"], data["email"].lower()
        link.expires_at = timezone.now() + timedelta(days=data["days"])
        link.save()
        return link


class ChangesForm(forms.Form):
    """Why there is a new version of the plan."""

    changes = forms.CharField(
        label=say("What changed, when, and why?"),
        max_length=2000,
        validators=[in_english],
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text=say(
            "The EU allows a new method only for a reason, such as a new furnace, fuel, "
            "supplier or meter, or a more accurate way to measure. This is printed in the plan."
        ),
    )
