from django.db import migrations

from core.tenancy import enable_rls

IMMUTABLE = """
CREATE FUNCTION capture_calculationrun_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'calculations are never changed or deleted; run a new one';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER no_update_delete BEFORE UPDATE OR DELETE ON capture_calculationrun
    FOR EACH ROW EXECUTE FUNCTION capture_calculationrun_immutable();
CREATE TRIGGER no_truncate BEFORE TRUNCATE ON capture_calculationrun
    FOR EACH STATEMENT EXECUTE FUNCTION capture_calculationrun_immutable();
"""

UNDO = """
DROP TRIGGER no_truncate ON capture_calculationrun;
DROP TRIGGER no_update_delete ON capture_calculationrun;
DROP FUNCTION capture_calculationrun_immutable();
"""


class Migration(migrations.Migration):
    dependencies = [("capture", "0010_calculation_run")]

    operations = [
        enable_rls("capture_calculationrun"),
        migrations.RunSQL(IMMUTABLE, UNDO),
    ]
