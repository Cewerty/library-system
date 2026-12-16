from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.db.models import BooleanField, CheckConstraint
from django.db.models.expressions import RawSQL
from django.utils import timezone


class AuditEvent(models.Model):
    """Read-only domain audit event stored in PostgreSQL (ADR-0005/0009).

    Payload is a JSON object whose exact allowed keys are validated by
    AuditRecorder before insertion; secrets, tokens, passwords and excessive
    PII never enter the schema. No DB triggers/signals are used; read-only
    restrictions for all roles including superuser belong to application/Admin
    layers.
    """

    actor_id: int | None
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="audit_events",
    )
    action = models.CharField(max_length=64)
    entity_type = models.CharField(max_length=64)
    entity_id = models.BigIntegerField()
    occurred_at = models.DateTimeField(default=timezone.now)
    correlation_id = models.UUIDField(default=uuid.uuid4)
    payload = models.JSONField()

    class Meta:
        indexes = [
            models.Index(
                fields=["occurred_at", "id"],
                name="audit_event_occurred_id_idx",
            ),
            models.Index(
                fields=["entity_type", "entity_id"],
                name="audit_event_entity_idx",
            ),
        ]
        constraints = [
            CheckConstraint(
                condition=RawSQL(
                    "btrim(\"action\") <> ''",
                    [],
                    output_field=BooleanField(),
                ),
                name="audit_event_action_nonblank",
            ),
            CheckConstraint(
                condition=RawSQL(
                    "btrim(\"entity_type\") <> ''",
                    [],
                    output_field=BooleanField(),
                ),
                name="audit_event_entity_type_nonblank",
            ),
            CheckConstraint(
                condition=RawSQL(
                    "jsonb_typeof(\"payload\") = 'object'",
                    [],
                    output_field=BooleanField(),
                ),
                name="audit_event_payload_is_object",
            ),
        ]
