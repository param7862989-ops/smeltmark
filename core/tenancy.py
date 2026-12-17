"""Tenant isolation with Postgres row-level security.

Every tenant table gets a policy that only shows rows whose organisation_id matches the
`app.current_org` setting. With no tenant set, no rows are visible (fail closed).
"""

from contextlib import contextmanager

from django.db import connection, migrations


def set_tenant(org_id) -> None:
    with connection.cursor() as c:
        c.execute("SELECT set_config('app.current_org', %s, false)", [str(org_id or "")])


@contextmanager
def tenant(org_id):
    """Run a block as one organisation, e.g. in a background job or a test."""
    set_tenant(org_id)
    try:
        yield
    finally:
        set_tenant(None)


def enable_rls(table: str) -> migrations.RunSQL:
    """Migration operation: turn on forced RLS for a tenant table."""
    current = "NULLIF(current_setting('app.current_org', true), '')::uuid"
    return migrations.RunSQL(
        f"""
        ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON {table}
            USING (organisation_id = {current})
            WITH CHECK (organisation_id = {current});
        """,
        f"""
        DROP POLICY tenant_isolation ON {table};
        ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;
        ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;
        """,
    )


class TenantMiddleware:
    """Sets request.org, request.role and request.can_edit from the session's chosen
    organisation, and scopes the database connection to it for the whole request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from .models import Membership

        request.org = request.role = None
        org_id = request.session.get("org_id")
        if request.user.is_authenticated and org_id:
            m = (
                Membership.objects.select_related("organisation")
                .filter(user=request.user, organisation_id=org_id)
                .first()
            )
            if m:
                request.org, request.role = m.organisation, m.role
        request.can_edit = request.role in Membership.EDIT_ROLES
        set_tenant(request.org.id if request.org else None)
        try:
            return self.get_response(request)
        finally:
            set_tenant(None)
