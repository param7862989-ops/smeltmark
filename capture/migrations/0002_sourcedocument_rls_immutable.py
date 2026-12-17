from django.db import migrations

from core.tenancy import enable_rls

IMMUTABLE = """
CREATE FUNCTION capture_sourcedocument_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'source documents are never changed or deleted; add a new version';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER no_update_delete BEFORE UPDATE OR DELETE ON capture_sourcedocument
    FOR EACH ROW EXECUTE FUNCTION capture_sourcedocument_immutable();
CREATE TRIGGER no_truncate BEFORE TRUNCATE ON capture_sourcedocument
    FOR EACH STATEMENT EXECUTE FUNCTION capture_sourcedocument_immutable();
"""

UNDO = """
DROP TRIGGER no_truncate ON capture_sourcedocument;
DROP TRIGGER no_update_delete ON capture_sourcedocument;
DROP FUNCTION capture_sourcedocument_immutable();
"""


class Migration(migrations.Migration):
    dependencies = [("capture", "0001_initial")]

    operations = [
        enable_rls("capture_sourcedocument"),
        migrations.RunSQL(IMMUTABLE, UNDO),
    ]
