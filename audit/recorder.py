from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from datetime import datetime
from uuid import UUID

import structlog
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction
from django.utils import timezone

from audit.contracts import validate_audit_payload
from audit.models import AuditEvent

_audit_logger = structlog.get_logger("library.audit")


class DjangoAuditRecorder:
    """Real recorder: validates payload then inserts into the current transaction."""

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
        validate_audit_payload(action, payload)
        event = AuditEvent.objects.create(
            actor=actor,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            occurred_at=occurred_at or timezone.now(),
            correlation_id=correlation_id,
            payload=dict(payload),
        )
        raw_actor_id = getattr(actor, "pk", None) if actor is not None else None
        actor_id = (
            raw_actor_id
            if isinstance(raw_actor_id, int) and not isinstance(raw_actor_id, bool)
            else None
        )

        # Operational log only: identifiers and action, never the audit payload.
        # Emit success only after the surrounding transaction commits so a
        # rolled-back mutation does not leave a false audit.event in stdout.
        def _log_committed_event() -> None:
            with suppress(Exception):
                _audit_logger.info(
                    "audit.event",
                    component="audit",
                    operation="record_audit_event",
                    outcome="success",
                    action=action,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    actor_id=actor_id,
                    correlation_id=str(correlation_id),
                )

        transaction.on_commit(_log_committed_event)
        return event


class FakeAuditRecorder:
    """In-memory recorder for unit tests; validates payload schema as well."""

    def __init__(self) -> None:
        self.records: list[AuditEvent] = []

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
        validate_audit_payload(action, payload)
        raw_actor_id = getattr(actor, "pk", None) if actor is not None else None
        actor_id = raw_actor_id if isinstance(raw_actor_id, int) else None
        event = AuditEvent(
            actor_id=actor_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            occurred_at=occurred_at or timezone.now(),
            correlation_id=correlation_id,
            payload=dict(payload),
        )
        self.records.append(event)
        return event
