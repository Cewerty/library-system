from __future__ import annotations

from django.conf import settings
from django.db import models
from django.db.models import BooleanField, CheckConstraint, F, Q, UniqueConstraint
from django.db.models.expressions import RawSQL
from django.utils import timezone


class Loan(models.Model):
    """Loan with PostgreSQL-enforced integrity invariants INV-01/11/14/18/22."""

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Активен"
        RETURNED = "RETURNED", "Возвращён"
        LOST = "LOST", "Утерян"
        CANCELLED = "CANCELLED", "Отменён"

    copy_id: int
    reader_id: int
    copy = models.ForeignKey(
        "catalog.BookCopy",
        on_delete=models.PROTECT,
        related_name="loans",
    )
    reader = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="loans",
    )
    issued_at = models.DateTimeField()
    due_date = models.DateField()
    status = models.CharField(max_length=16, choices=Status.choices)
    closed_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.TextField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["status", "due_date"], name="circ_loan_status_due_idx"),
        ]
        constraints = [
            UniqueConstraint(
                fields=["copy"],
                condition=Q(status="ACTIVE"),
                name="circulation_loan_one_active_per_copy",
            ),
            CheckConstraint(
                condition=Q(status__in=["ACTIVE", "RETURNED", "LOST", "CANCELLED"]),
                name="circulation_loan_status_valid",
            ),
            CheckConstraint(
                condition=Q(status="ACTIVE", closed_at__isnull=True)
                | (Q(status__in=["RETURNED", "LOST", "CANCELLED"]) & Q(closed_at__isnull=False)),
                name="circulation_loan_status_closed_consistent",
            ),
            CheckConstraint(
                condition=Q(closed_at__isnull=True) | Q(closed_at__gte=F("issued_at")),
                name="circulation_loan_closed_after_issued",
            ),
            CheckConstraint(
                condition=RawSQL(
                    '("due_date" >= (("issued_at" AT TIME ZONE \'Asia/Yekaterinburg\')::date))',
                    [],
                    output_field=BooleanField(),
                ),
                name="circulation_loan_due_date_local_issued",
            ),
            CheckConstraint(
                condition=RawSQL(
                    '("status" <> \'CANCELLED\' AND "cancellation_reason" IS NULL) '
                    'OR ("status" = \'CANCELLED\' AND "cancellation_reason" IS NOT NULL '
                    "AND btrim(\"cancellation_reason\") <> '' "
                    'AND "cancellation_reason" = btrim("cancellation_reason"))',
                    [],
                    output_field=BooleanField(),
                ),
                name="circulation_loan_cancel_reason",
            ),
        ]


class ReturnIdempotencyRecord(models.Model):
    """Saved successful return result for idempotency key replay (ADR-0015).

    Scope and semantics:
    - unique pair is (actor_id, key), where key is the UUID from the hidden
      POST form; different actors may independently use the same UUID;
    - the record stores the original closed_at and selected copy_status
      together with loan/actor references, in the same transaction as Loan,
      BookCopy and AuditEvent;
    - replay by the same actor with the same key and typed parameters
      (loan_id, copy_status) returns the saved original result without
      mutation or audit, even after a return reversal changed current state;
    - the same key with a different loan_id or copy_status is a conflict;
    - a new key for an already closed/returned loan is rejected by the return
      service; rollback removes this record together with the effect;
    - there is no TTL in the internal MVP (ADR-0015 p.4).
    """

    class CopyStatus(models.TextChoices):
        OK = "OK", "Исправен"
        DAMAGED = "DAMAGED", "Повреждён"

    actor_id: int
    loan_id: int
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="return_idempotency_records",
    )
    key = models.UUIDField()
    loan = models.ForeignKey(
        Loan,
        on_delete=models.PROTECT,
        related_name="return_results",
    )
    copy_status = models.CharField(max_length=16, choices=CopyStatus.choices)
    closed_at = models.DateTimeField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["actor", "key"],
                name="circulation_return_actor_key_uniq",
            ),
            CheckConstraint(
                condition=Q(copy_status__in=["OK", "DAMAGED"]),
                name="circulation_return_copy_status_valid",
            ),
        ]
