from django.db import migrations

from core.tenancy import enable_rls


class Migration(migrations.Migration):
    dependencies = [("capture", "0016_carbon_readings")]

    operations = [enable_rls("capture_carbonreading")]
