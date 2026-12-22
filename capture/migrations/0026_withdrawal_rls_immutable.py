from django.db import migrations

from core.tenancy import enable_rls

IMMUTABLE = """
CREATE FUNCTION capture_withdrawal_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'withdrawals are never changed or deleted';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER no_update_delete BEFORE UPDATE OR DELETE ON capture_withdrawal
    FOR EACH ROW EXECUTE FUNCTION capture_withdrawal_immutable();
CREATE TRIGGER no_truncate BEFORE TRUNCATE ON capture_withdrawal
    FOR EACH STATEMENT EXECUTE FUNCTION capture_withdrawal_immutable();
"""

UNDO = """
DROP TRIGGER no_truncate ON capture_withdrawal;
DROP TRIGGER no_update_delete ON capture_withdrawal;
DROP FUNCTION capture_withdrawal_immutable();
"""


class Migration(migrations.Migration):
    dependencies = [("capture", "0025_withdrawal")]

    operations = [
        enable_rls("capture_withdrawal"),
        migrations.RunSQL(IMMUTABLE, UNDO),
    ]
