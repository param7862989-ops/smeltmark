from .models import AuditEvent


def record(org, actor, action: str, target: str = "", **details) -> AuditEvent:
    """Write an audit event. The caller must already be scoped to `org` (see tenancy)."""
    return AuditEvent.objects.create(
        organisation=org,
        actor=actor if actor and actor.is_authenticated else None,
        action=action,
        target=target,
        details=details,
    )
