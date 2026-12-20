from django.db import migrations

from core.tenancy import enable_rls

IMMUTABLE = """
CREATE FUNCTION capture_monitoringplan_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'monitoring plans are never changed or deleted; make a new version';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER no_update_delete BEFORE UPDATE OR DELETE ON capture_monitoringplan
    FOR EACH ROW EXECUTE FUNCTION capture_monitoringplan_immutable();
CREATE TRIGGER no_truncate BEFORE TRUNCATE ON capture_monitoringplan
    FOR EACH STATEMENT EXECUTE FUNCTION capture_monitoringplan_immutable();
"""

UNDO = """
DROP TRIGGER no_truncate ON capture_monitoringplan;
DROP TRIGGER no_update_delete ON capture_monitoringplan;
DROP FUNCTION capture_monitoringplan_immutable();
"""


class Migration(migrations.Migration):
    dependencies = [("capture", "0018_monitoring_plan")]

    operations = [
        enable_rls("capture_meter"),
        enable_rls("capture_streammethod"),
        enable_rls("capture_plandetails"),
        enable_rls("capture_monitoringplan"),
        migrations.RunSQL(IMMUTABLE, UNDO),
    ]
