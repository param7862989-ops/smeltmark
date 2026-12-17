from django.db import migrations

from core.tenancy import enable_rls

APPEND_ONLY = """
CREATE FUNCTION core_auditevent_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'audit log is append-only';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER no_update_delete BEFORE UPDATE OR DELETE ON core_auditevent
    FOR EACH ROW EXECUTE FUNCTION core_auditevent_append_only();
CREATE TRIGGER no_truncate BEFORE TRUNCATE ON core_auditevent
    FOR EACH STATEMENT EXECUTE FUNCTION core_auditevent_append_only();
"""

UNDO = """
DROP TRIGGER no_truncate ON core_auditevent;
DROP TRIGGER no_update_delete ON core_auditevent;
DROP FUNCTION core_auditevent_append_only();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]

    operations = [
        enable_rls("core_auditevent"),
        migrations.RunSQL(APPEND_ONLY, UNDO),
    ]
