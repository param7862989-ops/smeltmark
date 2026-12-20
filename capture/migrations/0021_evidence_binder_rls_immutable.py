from django.db import migrations

from core.tenancy import enable_rls

IMMUTABLE = """
CREATE FUNCTION capture_evidencebinder_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'evidence binders are never changed or deleted; make a new version';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER no_update_delete BEFORE UPDATE OR DELETE ON capture_evidencebinder
    FOR EACH ROW EXECUTE FUNCTION capture_evidencebinder_immutable();
CREATE TRIGGER no_truncate BEFORE TRUNCATE ON capture_evidencebinder
    FOR EACH STATEMENT EXECUTE FUNCTION capture_evidencebinder_immutable();
"""

UNDO = """
DROP TRIGGER no_truncate ON capture_evidencebinder;
DROP TRIGGER no_update_delete ON capture_evidencebinder;
DROP FUNCTION capture_evidencebinder_immutable();
"""


class Migration(migrations.Migration):
    dependencies = [("capture", "0020_evidence_binder")]

    operations = [
        enable_rls("capture_evidencebinder"),
        migrations.RunSQL(IMMUTABLE, UNDO),
    ]
