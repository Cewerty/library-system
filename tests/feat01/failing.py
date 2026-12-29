from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from django.contrib.auth.base_user import AbstractBaseUser

from audit.models import AuditEvent


class FailingAuditRecorder:
    """Real recorder contract failure used to prove transactional rollback."""

    def __init__(self) -> None:
        self.calls = 0

    def record(
        self,
        *,
        actor: AbstractBaseUser | None,
        action: str,
        entity_type: str,
        entity_id: int,
        correlation_id: UUID,
        payload: Mapping[str, object],
        occurred_at: datetime | None = None,
    ) -> AuditEvent:
        del actor, action, entity_type, entity_id, correlation_id, payload, occurred_at
        self.calls += 1
        raise RuntimeError("simulated audit recorder failure")
