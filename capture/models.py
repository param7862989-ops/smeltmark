import uuid

from django.conf import settings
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
