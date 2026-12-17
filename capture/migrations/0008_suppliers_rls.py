from django.db import migrations

from core.tenancy import enable_rls


class Migration(migrations.Migration):
    dependencies = [("capture", "0007_suppliers")]

    operations = [
        enable_rls("capture_suppliedgood"),
        enable_rls("capture_supplierfigures"),
    ]
