import uuid
from datetime import date
from typing import NamedTuple

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.utils import timezone
from django.utils.functional import cached_property

from core.models import TenantModel
from core.words import known, say, stored

from .countries import COUNTRIES

MONTHS = stored("%(month)s to %(until)s")


class SourceDocument(TenantModel):
    """One uploaded file, exactly as received. Rows are never changed or deleted (a database
    trigger enforces it): a correction is a new row whose `replaces` points at the old one."""

    class Kind(models.TextChoices):
        ELECTRICITY_BILL = "electricity_bill", "Electricity bill"
        FUEL_INVOICE = "fuel_invoice", "Fuel invoice"
        MATERIAL_INVOICE = "material_invoice", "Raw material invoice"
        PRODUCTION_LOG = "production_log", "Production log"
        VERIFICATION_REPORT = "verification_report", "Supplier's verification report"
        LAB_REPORT = "lab_report", "Laboratory report on carbon"
        EVIDENCE = "evidence", "Other evidence, such as a calibration certificate"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    file = models.FileField(max_length=200)
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=50)  # from the file's own bytes, not the browser
    size = models.PositiveBigIntegerField()
    pages = models.PositiveIntegerField(default=1)
    sha256 = models.CharField(max_length=64)
    version = models.PositiveIntegerField(default=1)
    # One-to-one, so two people can't both replace the same version.
    replaces = models.OneToOneField(
        "self", null=True, on_delete=models.PROTECT, related_name="replaced_by"
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at"]
        constraints = [
            # A file may come back as another kind once it was withdrawn; documents.add refuses
            # every other second copy, so a bill is not counted twice.
            models.UniqueConstraint(
                fields=["organisation", "sha256", "kind"], name="one_copy_per_kind"
            )
        ]

    def __str__(self):
        return self.original_name

    @cached_property
    def withdrawn(self) -> "Withdrawal | None":
        """Only ever on the latest version, and it stands for the whole document."""
        return Withdrawal.objects.filter(document=self).select_related("withdrawn_by").first()

    @cached_property
    def uses(self) -> int:
        """Confirmed numbers taken from any version. A document that has some can't be withdrawn."""
        versions = self.versions()
        return sum(
            model.objects.filter(document__in=versions).count()
            for model in (ActivityRecord, SupplierFigures, CarbonReading)
        )

    @property
    def page_numbers(self):
        return range(1, self.pages + 1)

    def versions(self) -> list["SourceDocument"]:
        """Every version of this document, newest first."""
        rows = SourceDocument.objects.select_related("uploaded_by")
        latest = self
        while newer := rows.filter(replaces=latest).first():
            latest = newer
        chain = [latest]
        while chain[-1].replaces_id:
            chain.append(rows.get(pk=chain[-1].replaces_id))
        return chain


class Withdrawal(TenantModel):
    """A document uploaded by mistake. The file stays, as it was, and can still be opened; it is only
    left out of the list, the checks, the bill reader and new evidence binders. Rows are never
    changed or deleted (a database trigger enforces it)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.OneToOneField(
        SourceDocument, on_delete=models.PROTECT, related_name="withdrawal"
    )
    reason = models.CharField(max_length=300)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    withdrawn_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return say("%(document)s withdrawn", document=self.document)


class Installation(TenantModel):
    """The plant. One per company for now; drop the constraint when a customer has two."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("plant name", max_length=200)
    address = models.TextField(max_length=500)
    # The rest is what the operator's emissions report needs: (EU) 2025/2547, Annex IV, point 1.1(1).
    # Empty until someone fills it in; the report page says what is missing.
    unlocode = models.CharField("UN/LOCODE", max_length=5, blank=True)
    latitude = models.DecimalField(max_digits=8, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    registry_id = models.CharField("CBAM Registry number (optional)", max_length=100, blank=True)
    operator_registration = models.CharField(
        "company registration number", max_length=100, blank=True
    )
    operator_address = models.TextField("registered address", max_length=500, blank=True)
    # What only the EU's own spreadsheet asks for, with its limits; see eu_template.py.
    street = models.CharField("plant: street", max_length=70, blank=True)
    street_number = models.CharField("plant: number", max_length=35, blank=True)
    postcode = models.CharField("plant: PIN code", max_length=17, blank=True)
    city = models.CharField("plant: city", max_length=35, blank=True)
    operator_street = models.CharField("registered office: street", max_length=70, blank=True)
    operator_street_number = models.CharField(
        "registered office: number", max_length=35, blank=True
    )
    operator_postcode = models.CharField("registered office: PIN code", max_length=17, blank=True)
    operator_city = models.CharField("registered office: city", max_length=35, blank=True)
    operator_country = models.CharField(
        "registered office: country", max_length=2, choices=COUNTRIES, blank=True
    )
    operator_registry_id = models.CharField(
        "company's CBAM Registry number", max_length=25, blank=True
    )

    EU_FILE = (
        *("street", "street_number", "postcode", "city"),
        *("operator_street", "operator_street_number", "operator_postcode", "operator_city"),
        *("operator_country", "operator_registry_id"),
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organisation"], name="one_installation_per_org")
        ]

    def __str__(self):
        return self.name

    def facts(self) -> dict:
        return self.identity() | self.eu_file()

    def eu_file(self) -> dict:
        """What was given for the EU's spreadsheet, and nothing for what wasn't."""
        return {name: value for name in self.EU_FILE if (value := getattr(self, name))}

    def identity(self) -> dict:
        """What the reports and the monitoring plan print."""
        fields = ("name", "address", "unlocode", "registry_id")
        operator = ("operator_registration", "operator_address")
        return {
            **{name: getattr(self, name) for name in fields + operator},
            "coordinates": self.coordinates,
        }

    @property
    def coordinates(self) -> str:
        return "" if self.latitude is None else f"{self.latitude:.6f}, {self.longitude:.6f}"


def format_cn(code: str) -> str:
    """72071114 -> 7207 11 14"""
    return f"{code[:4]} {code[4:6]} {code[6:]}"


class Process(TenantModel):
    """One production process and the goods it makes."""

    class Route(models.TextChoices):
        INDUCTION_FURNACE = "induction_furnace", "Induction furnace"
        ELECTRIC_ARC_FURNACE = "electric_arc_furnace", "Electric arc furnace"
        ROLLING_MILL = "rolling_mill", "Rolling mill"
        SPONGE_IRON = "sponge_iron", "Sponge iron kiln"
        OTHER = "other", "Other"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    installation = models.ForeignKey(Installation, on_delete=models.PROTECT)
    name = models.CharField(max_length=100)
    route = models.CharField("production route", max_length=30, choices=Route.choices)
    cn_codes = ArrayField(models.CharField(max_length=8))
    # The rest is for the monitoring plan: (EU) 2025/2547, Annex II, points A.5(2), (3) and (9).
    # Empty until someone fills it in; the plan page says what is missing.
    description = models.TextField("what happens in it", max_length=2000, blank=True)
    emission_sources = models.TextField("where CO2 comes out", max_length=2000, blank=True)
    # Article 4(9): what it makes may include a precursor it uses up itself.
    joint = models.BooleanField(null=True)
    joint_codes = ArrayField(models.CharField(max_length=8), default=list, blank=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["installation", "name"], name="one_name_per_plant")
        ]

    def __str__(self):
        return self.name

    @property
    def melts(self) -> bool:
        return self.route in (self.Route.INDUCTION_FURNACE, self.Route.ELECTRIC_ARC_FURNACE)

    @property
    def carbon_items(self) -> tuple[str, ...]:
        """Whose carbon the calculation counts, apart from what is added to burn. Only melting and
        making iron from ore have a carbon balance; see `_carbon` in emissions.py."""
        if self.melts:
            return ("output", *METALS)
        return ("output",) if self.route == self.Route.SPONGE_IRON else ()

    def facts(self) -> dict:
        plan = ("description", "emission_sources", "joint", "joint_codes")
        return {name: getattr(self, name) for name in ("name", "route", "cn_codes", *plan)}

    @property
    def cn_codes_display(self) -> list[str]:
        return [format_cn(c) for c in self.cn_codes]


class Item(NamedTuple):
    label: str
    kind: str  # the document kind it usually comes from; also its paint colour
    units: tuple[str, ...]
    # CN codes (how they start) of a material that brings emissions of its own into the process,
    # from Annex I of Regulation (EU) 2023/956. Scrap and other alloys aren't in it.
    cn: tuple[str, ...] = ()


# What a plant can record, in the units its bills use.
ITEMS = {
    "electricity": Item("Electricity", "electricity_bill", ("kWh", "MWh")),
    "non_coking_coal": Item("Non-coking coal (steam coal)", "fuel_invoice", ("t", "kg")),
    "coking_coal": Item("Coking coal", "fuel_invoice", ("t", "kg")),
    "lignite": Item("Lignite (brown coal)", "fuel_invoice", ("t", "kg")),
    # Only on entries from before the type was asked for; the checks ask for it. Not offered.
    "coal": Item("Coal, type not given", "fuel_invoice", ("t", "kg")),
    "furnace_oil": Item("Furnace oil", "fuel_invoice", ("L", "kL", "kg", "t")),
    "diesel": Item("Diesel", "fuel_invoice", ("L", "kL")),
    "lpg": Item("LPG", "fuel_invoice", ("kg", "t")),
    "natural_gas": Item("Natural gas", "fuel_invoice", ("SCM", "MMBtu")),
    "scrap": Item("Steel scrap", "material_invoice", ("t", "kg")),
    "iron_scrap": Item("Cast iron scrap", "material_invoice", ("t", "kg")),
    "sponge_iron": Item("Sponge iron", "material_invoice", ("t", "kg"), ("7203",)),
    "pig_iron": Item("Pig iron", "material_invoice", ("t", "kg"), ("7201",)),
    "ferro_alloys": Item(
        "Ferro-manganese, chrome or nickel",
        "material_invoice",
        ("t", "kg"),
        ("72021", "72024", "72026"),
    ),
    "other_alloys": Item("Other alloys, such as ferro-silicon", "material_invoice", ("t", "kg")),
    "billets": Item(
        "Billets or ingots", "material_invoice", ("t", "kg"), ("7206", "7207", "7218", "7224")
    ),
    "electrodes": Item("Graphite electrodes", "material_invoice", ("t", "kg")),
    "charge_carbon": Item("Carbon raiser", "material_invoice", ("t", "kg")),
    "petroleum_coke": Item("Petroleum coke", "material_invoice", ("t", "kg")),
    "limestone": Item("Limestone (not burnt lime)", "material_invoice", ("t", "kg")),
    "dolomite": Item("Dolomite (not burnt)", "material_invoice", ("t", "kg")),
    "output": Item("Steel made", "production_log", ("t", "kg")),
}
# Each type has its own factor, so coal can't be calculated without it.
COAL_TYPES = ("non_coking_coal", "coking_coal", "lignite")
# Used in making steel, but steel isn't made of them.
CARBONATES = ("limestone", "dolomite")
METALS = ("scrap", "iron_scrap", "sponge_iron", "pig_iron", "billets")
ADDED_CARBON = ("electrodes", "charge_carbon", "petroleum_coke")
# Their carbon depends on the grade, so it comes from the supplier's test certificate.
ALLOYS = ("ferro_alloys", "other_alloys")
ITEM_GROUPS = {
    "electricity_bill": "Electricity",
    "fuel_invoice": "Fuel burned",
    "material_invoice": "Material used",
    "production_log": "Production",
}
for _item in ITEMS.values():
    known(_item.label)
ITEM_CHOICES = [
    (group, [(key, i.label) for key, i in ITEMS.items() if i.kind == kind])
    for kind, group in ITEM_GROUPS.items()
]
UNIT_CHOICES = [
    ("kWh", "kWh"),
    ("MWh", "MWh"),
    ("t", "tonnes (t)"),
    ("kg", "kg"),
    ("L", "litres (L)"),
    ("kL", "kilolitres (kL)"),
    ("SCM", "standard cubic metres (SCM)"),
    ("MMBtu", "MMBtu"),
]


class SuppliedGood(TenantModel):
    """A material the plant buys that brings emissions with it, and who made it. The fields are
    what Implementing Regulation (EU) 2025/2547, Annex IV, points 22, 23 and 28 ask for."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.CharField(
        "what you buy",
        max_length=30,
        choices=[(key, i.label) for key, i in ITEMS.items() if i.cn],
    )
    cn_code = models.CharField("CN code", max_length=8)
    maker = models.CharField("who makes it", max_length=200)
    plant = models.CharField("their plant (optional)", max_length=200, blank=True)
    country = models.CharField("country it is made in", max_length=2, choices=COUNTRIES)

    class Meta:
        ordering = ["item", "maker", "plant"]
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "cn_code", "maker", "plant"], name="one_row_per_good"
            )
        ]

    def __str__(self):
        return say("%(item)s from %(made_by)s", item=self.get_item_display(), made_by=self.made_by)

    @property
    def made_by(self) -> str:
        return f"{self.maker}, {self.plant}" if self.plant else self.maker

    @property
    def cn_code_display(self) -> str:
        return format_cn(self.cn_code)

    def facts(self) -> dict:
        fields = ("item", "cn_code", "maker", "plant", "country")
        return {name: getattr(self, name) for name in fields}


class SupplierFigures(TenantModel):
    """What a verification report says one supplied good emitted, per tonne, in one year.

    Annex II, points 4 and 5 of (EU) 2025/2547: a supplier's own figures count only when they
    come from a report by an accredited verifier that covers the period. Otherwise the EU default
    value must be used, so a figure without a report has no place here."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    good = models.ForeignKey(SuppliedGood, on_delete=models.PROTECT, related_name="figures")
    year = models.PositiveSmallIntegerField("year the report covers")
    direct = models.DecimalField(max_digits=12, decimal_places=6)  # both in t CO2e per tonne
    indirect = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    # Tonnes of CO2e per tonne, from the same report: (EU) 2025/2546, Annex, point 2.4(b). Without
    # it, (EU) 2025/2620 has a standard value.
    free_allocation = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    verifier = models.CharField("verifier", max_length=200)
    registry_id = models.CharField(
        "CBAM Registry number of their plant", max_length=100, blank=True
    )
    document = models.ForeignKey(SourceDocument, on_delete=models.PROTECT, related_name="figures")
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    confirmed_at = models.DateTimeField(auto_now=True)  # saving is confirming

    class Meta:
        ordering = ["-year"]
        constraints = [
            models.UniqueConstraint(fields=["good", "year"], name="one_set_of_figures_per_year"),
            models.CheckConstraint(
                condition=models.Q(direct__gte=0)
                & (models.Q(indirect__isnull=True) | models.Q(indirect__gte=0))
                & (models.Q(free_allocation__isnull=True) | models.Q(free_allocation__gte=0)),
                name="figures_not_negative",
            ),
        ]

    def __str__(self):
        return say("%(good)s, %(year)s", good=self.good, year=self.year)

    def facts(self) -> dict:
        return {
            "good": str(self.good_id),
            "year": self.year,
            "direct": f"{self.direct.normalize():f}",
            "indirect": None if self.indirect is None else f"{self.indirect.normalize():f}",
            "free_allocation": None
            if self.free_allocation is None
            else f"{self.free_allocation.normalize():f}",
            "verifier": self.verifier,
            "registry_id": self.registry_id,
            "document": str(self.document_id),
        }


class Reading(TenantModel):
    """One attempt by the AI to read a document. What it found is only ever a suggestion: it
    fills in the entry form, and a person confirms or corrects it there."""

    class Status(models.TextChoices):
        WAITING = "waiting"
        DONE = "done"
        FAILED = "failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(SourceDocument, on_delete=models.PROTECT, related_name="readings")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.WAITING)
    model = models.CharField(max_length=100, blank=True)
    answer = models.JSONField(default=dict)  # exactly what the AI returned
    problem = models.CharField(max_length=300, blank=True)  # why it failed, for the user
    asked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    asked_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ["-asked_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["document"],
                condition=models.Q(status="waiting"),
                name="one_reading_at_a_time",
            )
        ]


class ActivityRecord(TenantModel):
    """One number a named person has confirmed, e.g. 41,200 kWh for Melting in October 2026.
    It comes from a document, or it is a manual entry whose note says where it came from.
    Suggestions from bill reading never go here: only what a person confirms."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    process = models.ForeignKey(Process, on_delete=models.PROTECT, related_name="entries")
    month = models.DateField()  # always the 1st
    item = models.CharField(max_length=30, choices=ITEM_CHOICES)
    quantity = models.DecimalField(max_digits=18, decimal_places=6)
    unit = models.CharField(max_length=10, choices=UNIT_CHOICES)
    document = models.ForeignKey(
        SourceDocument, null=True, on_delete=models.PROTECT, related_name="entries"
    )
    # Who made a material that brings emissions with it: a supplier, or another of our processes.
    good = models.ForeignKey(
        SuppliedGood, null=True, on_delete=models.PROTECT, related_name="entries"
    )
    made_in = models.ForeignKey(
        Process, null=True, on_delete=models.PROTECT, related_name="passed_on"
    )
    carbon = models.DecimalField(  # only for ALLOYS
        "carbon content, in %", max_digits=5, decimal_places=3, null=True, blank=True
    )
    # Which good this steel is. Only for "output" of a process that makes several; see `made_code`.
    cn_code = models.CharField("CN code of what was made", max_length=8, blank=True)
    note = models.CharField(max_length=500, blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    confirmed_at = models.DateTimeField(auto_now=True)  # saving is confirming

    class Meta:
        ordering = ["month", "process__name", "item", "confirmed_at"]
        constraints = [
            # A double click or a re-typed bill must not count twice.
            models.UniqueConstraint(
                fields=["process", "month", "item", "document", "good", "made_in", "cn_code"],
                nulls_distinct=False,
                name="one_entry_per_source",
            ),
            models.CheckConstraint(
                condition=models.Q(document__isnull=False) | ~models.Q(note=""),
                name="entry_has_a_source",
            ),
            models.CheckConstraint(condition=models.Q(quantity__gte=0), name="entry_not_negative"),
            models.CheckConstraint(
                condition=models.Q(carbon=None) | models.Q(carbon__gte=0, carbon__lte=10),
                name="entry_carbon_is_possible",
            ),
            models.CheckConstraint(condition=models.Q(month__day=1), name="entry_month_is_1st"),
            models.CheckConstraint(
                condition=models.Q(good=None) | models.Q(made_in=None), name="entry_has_one_maker"
            ),
        ]

    def __str__(self):
        return say(
            "%(item)s, %(month)s, %(process)s",
            item=self.get_item_display(),
            month=f"{self.month:%B %Y}",
            process=self.process,
        )

    @property
    def kind(self) -> str:
        return ITEMS[self.item].kind

    @property
    def needs_maker(self) -> bool:
        """It brings emissions with it, and nobody has said whose."""
        return bool(ITEMS[self.item].cn) and not (self.good_id or self.made_in_id)

    @property
    def made_code(self) -> str:
        """The CN code of steel made, or nothing if nobody has said which of several it is."""
        if self.item != "output":
            return ""
        codes = self.process.cn_codes
        if len(codes) == 1:
            return codes[0]
        return self.cn_code if self.cn_code in codes else ""

    @property
    def needs_carbon(self) -> bool:
        """An alloy that was melted, and nobody has said how much carbon is in it."""
        return self.item in ALLOYS and self.process.melts and self.carbon is None

    def facts(self) -> dict:
        """The values that matter, for the audit log."""
        return {
            "carbon": None if self.carbon is None else f"{self.carbon.normalize():f}",
            "month": f"{self.month:%Y-%m}",
            "process": str(self.process_id),
            "item": self.item,
            "quantity": f"{self.quantity.normalize():f}",
            "unit": self.unit,
            "note": self.note,
            "document": str(self.document_id) if self.document_id else None,
            "good": str(self.good_id) if self.good_id else None,
            "made_in": str(self.made_in_id) if self.made_in_id else None,
            "cn_code": self.cn_code,
        }


class CarbonReading(TenantModel):
    """The carbon in one sample, from a laboratory's report: (EU) 2025/2547, Annex II, point B.5.4.

    It holds only for the months its sample stands for. A laboratory that isn't accredited must be
    economically independent of the plant (point B.5.4.3), so a plant's own spectrometer doesn't
    count unless its laboratory is accredited."""

    class Lab(models.TextChoices):
        ACCREDITED = "accredited", "Accredited, such as by NABL"
        INDEPENDENT = "independent", "Independent, not accredited"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    process = models.ForeignKey(Process, on_delete=models.PROTECT, related_name="carbon_readings")
    item = models.CharField(
        max_length=30, choices=[(key, ITEMS[key].label) for key in ("output", *METALS)]
    )
    sample = models.CharField("sample or heat number", max_length=100)
    carbon = models.DecimalField("carbon, in %", max_digits=6, decimal_places=4)
    first = models.DateField()  # the months the sample stands for, both always the 1st
    last = models.DateField()
    lab = models.CharField("laboratory", max_length=200)
    lab_type = models.CharField(max_length=20, choices=Lab.choices)
    accreditation = models.CharField(max_length=100, blank=True)
    reason = models.CharField(max_length=500, blank=True)  # why no accredited laboratory was used
    method = models.CharField(max_length=200)
    document = models.ForeignKey(
        SourceDocument, on_delete=models.PROTECT, related_name="carbon_readings"
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    confirmed_at = models.DateTimeField(auto_now=True)  # saving is confirming

    class Meta:
        ordering = ["first", "process__name", "item", "sample"]
        constraints = [
            models.UniqueConstraint(  # a sample typed twice would weigh double
                fields=["document", "process", "item", "sample"], name="one_reading_per_sample"
            ),
            models.CheckConstraint(
                condition=models.Q(carbon__gte=0, carbon__lte=7), name="reading_carbon_is_possible"
            ),
            models.CheckConstraint(
                condition=models.Q(first__day=1, last__day=1, first__lte=models.F("last")),
                name="reading_months_in_order",
            ),
            models.CheckConstraint(
                condition=(models.Q(lab_type="accredited") & ~models.Q(accreditation=""))
                | (models.Q(lab_type="independent") & ~models.Q(reason="")),
                name="reading_lab_is_accepted",
            ),
        ]

    def __str__(self):
        return say(
            "Carbon in %(item)s, %(process)s, sample %(sample)s",
            item=say(self.get_item_display()).lower(),
            process=self.process,
            sample=self.sample,
        )

    @classmethod
    def in_year(cls, year):
        january, december = (date(year, month, 1) for month in (1, 12))
        rows = cls.objects.filter(first__lte=december, last__gte=january)
        return rows.select_related("process", "document")

    def covers(self, month) -> bool:
        return self.first <= month <= self.last

    @property
    def material(self) -> str:
        """What was analysed, as the form names it."""
        return f"{self.process_id}:{self.item}"

    @property
    def period(self) -> str:
        if self.first == self.last:
            return f"{self.first:%B %Y}"
        return say(
            MONTHS,
            month=f"{self.first:%B %Y}",
            until=f"{self.last:%B %Y}",
        )

    def facts(self) -> dict:
        names = ("item", "sample", "lab", "lab_type", "accreditation", "reason", "method")
        return {
            **{name: getattr(self, name) for name in names},
            "process": str(self.process_id),
            "carbon": f"{self.carbon.normalize():f}",
            "first": f"{self.first:%Y-%m}",
            "last": f"{self.last:%Y-%m}",
            "document": str(self.document_id),
        }


class CalculationRun(TenantModel):
    """One calculation of a year's emissions, exactly as it came out. Rows are never changed or
    deleted (a database trigger enforces it): new numbers mean a new run."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    year = models.PositiveSmallIntegerField()
    through = models.DateField()  # the last month it covers, always the 1st
    ruleset = models.CharField(max_length=50)
    factors = models.CharField(max_length=50)
    input_hash = models.CharField(max_length=64)  # of `inputs`
    inputs = models.JSONField()  # what went into the engine, so anyone can work it out again
    results = models.JSONField()  # what the page shows; see emissions.py
    calculated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    calculated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-calculated_at"]

    def __str__(self):
        return say("Emissions for %(year)s", year=self.year)

    @property
    def whole_year(self) -> bool:
        return self.through.month == 12


class YearDetails(TenantModel):
    """What the operator's emissions report must say about a year that isn't a monthly number:
    (EU) 2025/2547, Annex IV, point 1.1. An answer nobody has given yet stays empty."""

    class OwnPower(models.TextChoices):
        NONE = "none", "No"
        GENERATOR = "generator", "Yes, with generators, all used here"
        RENEWABLE = "renewable", "Yes, solar or wind, all used here"
        BOTH = "both", "Yes, generators and solar or wind, all used here"
        OTHER = "other", "Yes, from waste heat or a steam power plant, or some is sold"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    year = models.PositiveSmallIntegerField()
    outside_cbam = models.BooleanField(
        "Does the plant also run processes whose goods CBAM doesn't cover?", null=True
    )
    measured = models.BooleanField(
        "Do meters in a chimney measure the CO2 continuously?", null=True
    )
    zero_rated = models.BooleanField("Is any biomass or other zero-rated fuel burned?", null=True)
    heat = models.BooleanField(
        "Is steam, hot water or other heat bought from or sold to another plant, or piped from "
        "one process to another?",
        null=True,
    )
    waste_gas = models.BooleanField(
        "Is a gas that can still burn, such as kiln or furnace gas, collected and used, bought "
        "or sold?",
        null=True,
    )
    co2_transfer = models.BooleanField("Is CO2 captured, or sent to another plant?", null=True)
    own_power = models.CharField(
        "Does the plant make its own electricity?",
        max_length=10,
        choices=OwnPower.choices,
        blank=True,
    )
    own_power_mwh = models.DecimalField(
        "Electricity made here in the year, in MWh",
        max_digits=14,
        decimal_places=3,
        null=True,
        blank=True,
    )
    new_plant_months = models.PositiveSmallIntegerField(
        "If the plant started this year: how many months it was monitored (optional)",
        null=True,
        blank=True,
    )
    gaps = models.TextField("Data gaps and estimates", max_length=2000, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organisation", "year"], name="one_details_per_year")
        ]

    def facts(self) -> dict:
        fields = ("outside_cbam", "measured", "zero_rated", "heat", "waste_gas", "co2_transfer")
        power = self.own_power_mwh
        return {
            **{name: getattr(self, name) for name in fields},
            "own_power": self.own_power,
            "own_power_mwh": None if power is None else f"{power.normalize():f}",
            "new_plant_months": self.new_plant_months,
            "gaps": self.gaps,
        }


def _percent_of_mass(label):
    return models.DecimalField(label, max_digits=6, decimal_places=3, null=True, blank=True)


class GoodDetails(TenantModel):
    """What the report must say about one good in one year: Annex IV, point 2."""

    class Agent(models.TextChoices):
        COAL = "coal", "Coal"
        COKE = "coke", "Coke"
        NATURAL_GAS = "natural_gas", "Natural gas"
        HYDROGEN = "hydrogen", "Hydrogen"
        CHARCOAL = "charcoal", "Charcoal"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    year = models.PositiveSmallIntegerField()
    process = models.ForeignKey(Process, on_delete=models.CASCADE, related_name="good_details")
    cn_code = models.CharField(max_length=8)
    manganese = _percent_of_mass("manganese, in %")
    chromium = _percent_of_mass("chromium, in %")
    nickel = _percent_of_mass("nickel, in %")
    other_alloys = _percent_of_mass("all other alloying elements together, in %")
    carbon = _percent_of_mass("carbon, in %")
    pre_consumer = _percent_of_mass("part of the scrap that is pre-consumer, in %")
    reducing_agent = models.CharField(
        "main reducing agent", max_length=20, choices=Agent.choices, blank=True
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["process", "year", "cn_code"], name="one_details_per_good"
            )
        ]

    def facts(self) -> dict:
        numbers = ("manganese", "chromium", "nickel", "other_alloys", "carbon", "pre_consumer")
        found = {name: getattr(self, name) for name in numbers}
        return {
            **{k: None if v is None else f"{v.normalize():f}" for k, v in found.items()},
            "reducing_agent": self.get_reducing_agent_display(),
        }


class EmissionsReport(TenantModel):
    """One operator's emissions report and its summary, exactly as it was made. Rows are never changed or deleted
    (a database trigger enforces it): a correction is a new version."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(CalculationRun, on_delete=models.PROTECT, related_name="reports")
    year = models.PositiveSmallIntegerField()
    version = models.PositiveIntegerField()
    draft = models.BooleanField()  # made before the year was over
    details = models.JSONField()  # everything in it that isn't in the run; see reports.py
    file = models.FileField(max_length=200)
    sha256 = models.CharField(max_length=64)
    # Made together with the report. Empty only on reports from before there was a summary.
    summary_file = models.FileField(max_length=200, blank=True)
    summary_sha256 = models.CharField(max_length=64, blank=True)
    made_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    made_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-year", "-version"]
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "year", "version"], name="one_report_per_version"
            )
        ]

    def __str__(self):
        return say(
            "Emissions report %(year)s, version %(version)s", year=self.year, version=self.version
        )


# --- the monitoring plan ----------------------------------------------------


class Meter(TenantModel):
    """A meter or scale the plan relies on: (EU) 2025/2547, Annex II, points A.5(7)(b) and (22)(a)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("what you call it", max_length=100)
    serial = models.CharField("make and serial number (optional)", max_length=200, blank=True)
    location = models.CharField("exactly where it is", max_length=300)
    error = models.CharField("its largest error (optional)", max_length=100, blank=True)
    calibration = models.TextField("how it is calibrated and checked", max_length=1000)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["organisation", "name"], name="one_name_per_meter")
        ]

    def __str__(self):
        return self.name

    def facts(self) -> dict:
        fields = ("name", "serial", "location", "error", "calibration")
        return {name: getattr(self, name) for name in fields}


# Everything whose quantity needs a method. Electricity doesn't count for steel, and coal of no
# known type can't be calculated.
MEASURED = [key for key in ITEMS if key not in ("electricity", "coal")]


class StreamMethod(TenantModel):
    """How the quantity of one fuel, material or product of one process is found: (EU) 2025/2547,
    Annex II, points A.5(7), (8) and (10), and B.4."""

    class Source(models.TextChoices):
        POINT = "point", "Our own meter or scale, right where it is used or made"
        BATCH = "batch", "Our own scale, each delivery or batch"
        INVOICE = "invoice", "The supplier's invoices"
        THEIRS = "theirs", "Readings of a supplier's meter"

    class Why(models.TextChoices):  # point B.4.2
        NONE_HERE = "none_here", "We have no meter or scale for it"
        COST = "cost", "Our own isn't technically possible or would cost too much"
        BETTER = "better", "Theirs is more reliable, and we have evidence"

    # Added up from deliveries or batches, so stock has to be corrected for: point B.4.1(b).
    BATCHWISE = (Source.BATCH, Source.INVOICE)
    NOT_OURS = (Source.INVOICE, Source.THEIRS)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    process = models.ForeignKey(Process, on_delete=models.CASCADE, related_name="methods")
    item = models.CharField(max_length=30, choices=[(key, ITEMS[key].label) for key in MEASURED])
    source = models.CharField(max_length=10, choices=Source.choices)
    meter = models.ForeignKey(Meter, null=True, blank=True, on_delete=models.PROTECT)
    stock = models.TextField(max_length=1000, blank=True)
    why = models.CharField(max_length=10, choices=Why.choices, blank=True)
    justification = models.TextField(max_length=1000, blank=True)
    split = models.TextField(max_length=1000, blank=True)
    cross_check = models.TextField(max_length=1000, blank=True)
    sampling = models.TextField(max_length=2000, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["process", "item"], name="one_method_per_stream")
        ]

    def __str__(self):
        return say("%(item)s, %(process)s", item=self.get_item_display(), process=self.process)

    def facts(self) -> dict:
        texts = ("stock", "why", "justification", "split", "cross_check", "sampling")
        return {
            "process": str(self.process_id),
            "item": self.item,
            "source": self.source,
            "meter": str(self.meter_id) if self.meter_id else None,
            **{name: getattr(self, name) for name in texts},
        }


class PlanDetails(TenantModel):
    """What the plan says about the whole plant: (EU) 2025/2547, Annex II, point A.5, its points 2, 13
    and 22."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    description = models.TextField("What the plant makes, and how", max_length=3000, blank=True)
    boundary = models.TextField("What is on the site but not counted", max_length=2000, blank=True)
    duties = models.TextField("Who does what", max_length=2000, blank=True)
    risks = models.TextField("What could go wrong with the numbers", max_length=3000, blank=True)
    reviews = models.TextField("How the numbers are reviewed", max_length=2000, blank=True)
    corrections = models.TextField(
        "What happens when something is wrong", max_length=2000, blank=True
    )
    outsourced = models.TextField("Work done by others", max_length=2000, blank=True)
    systems = models.TextField("Other computer systems", max_length=2000, blank=True)
    records = models.TextField("Where the papers are kept", max_length=2000, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organisation"], name="one_plan_details_per_org")
        ]

    TEXTS = (
        "description",
        "boundary",
        "duties",
        "risks",
        "reviews",
        "corrections",
        "outsourced",
        "systems",
        "records",
    )

    def __str__(self):
        return say("Plant and controls")

    def facts(self) -> dict:
        return {name: getattr(self, name) for name in self.TEXTS}


class MonitoringPlan(TenantModel):
    """One version of the monitoring plan, exactly as it was made. Rows are never changed or deleted
    (a database trigger enforces it): a change is a new version that says what changed and why."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    year = models.PositiveSmallIntegerField()
    version = models.PositiveIntegerField()
    changes = models.TextField(max_length=2000, blank=True)  # empty only on a plant's first plan
    details = models.JSONField()  # everything in it; see monitoring.py
    file = models.FileField(max_length=200)
    sha256 = models.CharField(max_length=64)
    made_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    made_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-year", "-version"]
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "year", "version"], name="one_plan_per_version"
            )
        ]

    def __str__(self):
        return say(
            "Monitoring plan %(year)s, version %(version)s", year=self.year, version=self.version
        )


class EvidenceBinder(TenantModel):
    """One version of what a verifier gets: a report, the plan and every document behind them. Rows
    are never changed or deleted (a database trigger enforces it).

    Only its index is stored. The index names the fingerprint of every other file, and those files
    never change either, so the ZIP is put together when someone downloads it."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    year = models.PositiveSmallIntegerField()
    version = models.PositiveIntegerField()
    report = models.ForeignKey(EmissionsReport, on_delete=models.PROTECT, related_name="+")
    plan = models.ForeignKey(MonitoringPlan, on_delete=models.PROTECT, related_name="+")
    details = models.JSONField()  # which documents, and who confirmed what; see binder.py
    file = models.FileField(max_length=200)  # the index
    sha256 = models.CharField(max_length=64)
    made_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    made_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-year", "-version"]
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "year", "version"], name="one_binder_per_version"
            )
        ]

    def __str__(self):
        return say(
            "Evidence binder %(year)s, version %(version)s", year=self.year, version=self.version
        )

    @property
    def draft(self) -> bool:
        return self.report.draft

    @property
    def size(self) -> int:
        """Of its documents, in bytes. The PDFs made here add little."""
        return sum(d["size"] for d in self.details["documents"])


class ShareLink(TenantModel):
    """One version of a binder, or of a report's summary, for one person outside the company. The
    person proves who they are with a code sent to `email`. What they open is in the audit log."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    binder = models.ForeignKey(EvidenceBinder, null=True, on_delete=models.PROTECT)
    report = models.ForeignKey(EmissionsReport, null=True, on_delete=models.PROTECT)
    name = models.CharField(max_length=100)
    email = models.EmailField()
    expires_at = models.DateTimeField()
    made_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    made_at = models.DateTimeField(auto_now_add=True)
    withdrawn_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ["-made_at"]
        constraints = [
            # A buyer's link never leads to a binder: it shows everything bought and made.
            models.CheckConstraint(
                condition=models.Q(binder=None) ^ models.Q(report=None), name="shares_one_thing"
            )
        ]

    def __str__(self):
        if self.binder:
            return str(self.binder)
        return say(
            "Summary of emissions report %(year)s, version %(version)s",
            year=self.report.year,
            version=self.report.version,
        )

    @property
    def draft(self) -> bool:
        return (self.binder or self.report).draft

    @property
    def live(self) -> bool:
        return self.withdrawn_at is None and self.expires_at > timezone.now()
