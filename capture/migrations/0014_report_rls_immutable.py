from django.db import migrations

from core.tenancy import enable_rls

IMMUTABLE = """
CREATE FUNCTION capture_emissionsreport_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'reports are never changed or deleted; make a new version';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER no_update_delete BEFORE UPDATE OR DELETE ON capture_emissionsreport
    FOR EACH ROW EXECUTE FUNCTION capture_emissionsreport_immutable();
CREATE TRIGGER no_truncate BEFORE TRUNCATE ON capture_emissionsreport
    FOR EACH STATEMENT EXECUTE FUNCTION capture_emissionsreport_immutable();
"""

UNDO = """
DROP TRIGGER no_truncate ON capture_emissionsreport;
DROP TRIGGER no_update_delete ON capture_emissionsreport;
DROP FUNCTION capture_emissionsreport_immutable();
"""


class Migration(migrations.Migration):
    dependencies = [("capture", "0013_report")]

    operations = [
        enable_rls("capture_yeardetails"),
        enable_rls("capture_gooddetails"),
        enable_rls("capture_emissionsreport"),
        migrations.RunSQL(IMMUTABLE, UNDO),
    ]
