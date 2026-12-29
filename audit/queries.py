from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import PermissionDenied
from django.db.models import Q, QuerySet

from accounts.models import UserRole
from audit.contracts import AUDIT_SCHEMAS
from audit.models import AuditEvent


def audit_events(
    actor: AbstractBaseUser,
    *,
    action: str | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
    actor_id: int | None = None,
) -> QuerySet[AuditEvent]:
    """Build a fresh scope per request, before Admin filters or pagination."""
    role = UserRole.objects.filter(user_id=actor.pk, user__is_active=True).first()
    events = AuditEvent.objects.order_by("-occurred_at", "-id")
    if role is None:
        raise PermissionDenied
    if role.role == UserRole.Role.LIBRARIAN.value:
        allowed = Q(pk__in=[])
        for entity in ("author", "category", "book", "book_copy", "loan"):
            actions = [name for name in AUDIT_SCHEMAS if name.startswith(entity + ".")]
            allowed |= Q(entity_type=entity, action__in=actions)
        events = events.filter(allowed)
    elif role.role != UserRole.Role.ADMIN.value:
        raise PermissionDenied
    if action is not None:
        events = events.filter(action=action)
    if entity_type is not None:
        events = events.filter(entity_type=entity_type)
    if entity_id is not None:
        events = events.filter(entity_id=entity_id)
    if actor_id is not None:
        events = events.filter(actor_id=actor_id)
    return events


def audit_event(actor: AbstractBaseUser, event_id: int) -> AuditEvent:
    return audit_events(actor).get(pk=event_id)
