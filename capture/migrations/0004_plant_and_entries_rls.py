from django.db import migrations

from core.tenancy import enable_rls


class Migration(migrations.Migration):
    dependencies = [("capture", "0003_plant_and_entries")]

    operations = [
        enable_rls("capture_installation"),
        enable_rls("capture_process"),
        enable_rls("capture_activityrecord"),
    ]
