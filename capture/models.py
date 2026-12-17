import uuid
from typing import NamedTuple

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models

from core.models import TenantModel


class SourceDocument(TenantModel):
    """One uploaded file, exactly as received. Rows are never changed or deleted (a database
    trigger enforces it): a correction is a new row whose `replaces` points at the old one."""

    class Kind(models.TextChoices):
        ELECTRICITY_BILL = "electricity_bill", "Electricity bill"
        FUEL_INVOICE = "fuel_invoice", "Fuel invoice"
        MATERIAL_INVOICE = "material_invoice", "Raw material invoice"
        PRODUCTION_LOG = "production_log", "Production log"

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
            models.UniqueConstraint(fields=["organisation", "sha256"], name="one_copy_per_org")
        ]

    def __str__(self):
        return self.original_name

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


class Installation(TenantModel):
    """The plant. One per company for now; drop the constraint when a customer has two."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("plant name", max_length=200)
    address = models.TextField(max_length=500)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organisation"], name="one_installation_per_org")
        ]

    def __str__(self):
        return self.name

    def facts(self) -> dict:
        return {"name": self.name, "address": self.address}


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

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["installation", "name"], name="one_name_per_plant")
        ]

    def __str__(self):
        return self.name

    def facts(self) -> dict:
        return {"name": self.name, "route": self.route, "cn_codes": self.cn_codes}

    @property
    def cn_codes_display(self) -> list[str]:
        return [f"{c[:4]} {c[4:6]} {c[6:]}" for c in self.cn_codes]


class Item(NamedTuple):
    label: str
    kind: str  # the document kind it usually comes from; also its paint colour
    units: tuple[str, ...]


# What a plant can record, in the units its bills use.
ITEMS = {
    "electricity": Item("Electricity", "electricity_bill", ("kWh", "MWh")),
    "coal": Item("Coal", "fuel_invoice", ("t", "kg")),
    "furnace_oil": Item("Furnace oil", "fuel_invoice", ("L", "kL", "kg", "t")),
    "diesel": Item("Diesel", "fuel_invoice", ("L", "kL")),
    "lpg": Item("LPG", "fuel_invoice", ("kg", "t")),
    "natural_gas": Item("Natural gas", "fuel_invoice", ("SCM", "MMBtu")),
    "scrap": Item("Steel scrap", "material_invoice", ("t", "kg")),
    "sponge_iron": Item("Sponge iron", "material_invoice", ("t", "kg")),
    "pig_iron": Item("Pig iron", "material_invoice", ("t", "kg")),
    "ferro_alloys": Item("Ferro-alloys", "material_invoice", ("t", "kg")),
    "billets": Item("Billets or ingots", "material_invoice", ("t", "kg")),
    "output": Item("Steel made", "production_log", ("t", "kg")),
}
ITEM_GROUPS = {
    "electricity_bill": "Electricity",
    "fuel_invoice": "Fuel burned",
    "material_invoice": "Material used",
    "production_log": "Production",
}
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
                fields=["process", "month", "item", "document"],
                nulls_distinct=False,
                name="one_entry_per_source",
            ),
            models.CheckConstraint(
                condition=models.Q(document__isnull=False) | ~models.Q(note=""),
                name="entry_has_a_source",
            ),
            models.CheckConstraint(condition=models.Q(quantity__gte=0), name="entry_not_negative"),
            models.CheckConstraint(condition=models.Q(month__day=1), name="entry_month_is_1st"),
        ]

    def __str__(self):
        return f"{self.get_item_display()}, {self.month:%B %Y}, {self.process}"

    @property
    def kind(self) -> str:
        return ITEMS[self.item].kind

    def facts(self) -> dict:
        """The values that matter, for the audit log."""
        return {
            "month": f"{self.month:%Y-%m}",
            "process": str(self.process_id),
            "item": self.item,
            "quantity": f"{self.quantity.normalize():f}",
            "unit": self.unit,
            "note": self.note,
            "document": str(self.document_id) if self.document_id else None,
        }
