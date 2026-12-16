from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from django.db import IntegrityError, connection, transaction

from audit.contracts import (
    AUDIT_SCHEMAS,
    AuditContractError,
    format_audit_date,
    format_audit_datetime,
    validate_audit_payload,
)
from audit.models import AuditEvent
from audit.recorder import DjangoAuditRecorder, FakeAuditRecorder
from catalog.models import Author
from tests.factories import make_user

SAMPLE_DATETIME = format_audit_datetime(datetime(2026, 12, 16, 10, 0, tzinfo=UTC))
SAMPLE_DATE = format_audit_date(date(2026, 12, 16))


def sample_payload(action: str) -> dict[str, object]:
    if action in {
        "user.registered",
        "user.recovery_code_issued",
        "user.recovery_completed",
    }:
        return {}
    if action in {"user.profile_updated"} or action.endswith((".created", ".updated")):
        return {"changed_fields": ["title"]}
    if action == "user.roles_changed":
        return {"roles_before": ["reader"], "roles_after": ["librarian"]}
    if action in {"user.deactivated", "user.reactivated"}:
        return {"is_active_before": True, "is_active_after": False}
    if action.endswith((".archived", ".restored")):
        return {"archived_at_before": None, "archived_at_after": SAMPLE_DATETIME}
    if action == "book_copy.status_changed":
        return {"status_before": "OK", "status_after": "DAMAGED"}
    if action == "loan.issued":
        return {
            "reader_id": 1,
            "copy_id": 2,
            "issued_at": SAMPLE_DATETIME,
            "due_date": SAMPLE_DATE,
        }
    if action in {"loan.returned", "loan.lost"}:
        return {
            "reader_id": 1,
            "copy_id": 2,
            "closed_at": SAMPLE_DATETIME,
            "copy_status_before": "OK",
            "copy_status_after": "OK",
        }
    if action == "loan.cancelled":
        return {
            "reader_id": 1,
            "copy_id": 2,
            "closed_at": SAMPLE_DATETIME,
            "reason": "ошибочная выдача",
        }
    if action == "loan.return_reversal":
        return {
            "reader_id": 1,
            "copy_id": 2,
            "closed_at_before": SAMPLE_DATETIME,
            "reason": "ошибочный возврат",
        }
    raise AssertionError(f"test sample missing for action {action}")


def test_audit_date_format_is_dd_mm_yyyy_and_datetime_has_offset() -> None:
    assert format_audit_date(date(2026, 12, 16)) == "16-12-2026"
    assert format_audit_datetime(datetime(2026, 12, 16, 10, 0, tzinfo=UTC)) == (
        "16-12-2026 15:00:00+05:00"
    )


@pytest.mark.parametrize("action", sorted(AUDIT_SCHEMAS))
def test_all_audit_schemas_accept_documented_payload(action: str) -> None:
    validate_audit_payload(action, sample_payload(action))


def test_audit_payload_rejects_unknown_extra_missing_forbidden_and_bad_types() -> None:
    with pytest.raises(AuditContractError):
        validate_audit_payload("unknown.action", {})
    with pytest.raises(AuditContractError):
        validate_audit_payload("loan.returned", {"unexpected": "secret"})
    with pytest.raises(AuditContractError):
        validate_audit_payload(
            "loan.returned",
            {
                "reader_id": 1,
                "copy_id": 2,
                "closed_at": SAMPLE_DATETIME,
                "copy_status_before": "OK",
            },
        )
    with pytest.raises(AuditContractError):
        validate_audit_payload(
            "user.profile_updated",
            {"changed_fields": ["first_name"], "password": "leak"},
        )
    with pytest.raises(AuditContractError):
        validate_audit_payload(
            "loan.issued", {**sample_payload("loan.issued"), "due_date": "2026-12-16"}
        )
    with pytest.raises(AuditContractError):
        validate_audit_payload(
            "user.roles_changed",
            {"roles_before": ["reader"], "roles_after": ["reader", "reader"]},
        )
    with pytest.raises(AuditContractError):
        validate_audit_payload(
            "loan.returned",
            {**sample_payload("loan.returned"), "copy_status_after": "ON_LOAN"},
        )
    with pytest.raises(AuditContractError):
        validate_audit_payload(
            "loan.cancelled",
            {**sample_payload("loan.cancelled"), "reason": "  "},
        )


def test_fake_audit_recorder_validates_and_records_without_db() -> None:
    recorder = FakeAuditRecorder()
    correlation_id = uuid4()
    event = recorder.record(
        actor=None,
        action="user.recovery_code_issued",
        entity_type="user",
        entity_id=5,
        correlation_id=correlation_id,
        payload={},
    )
    assert len(recorder.records) == 1
    assert event.action == "user.recovery_code_issued"
    assert event.correlation_id == correlation_id
    assert event.payload == {}

    with pytest.raises(AuditContractError):
        recorder.record(
            actor=None,
            action="user.recovery_code_issued",
            entity_type="user",
            entity_id=5,
            correlation_id=correlation_id,
            payload={"code": "secret"},
        )
    assert len(recorder.records) == 1


@pytest.mark.integration
@pytest.mark.django_db
def test_real_recorder_records_event_and_rolls_back_with_mutation() -> None:
    actor = make_user(role="librarian")
    recorder = DjangoAuditRecorder()
    correlation_id = uuid4()

    with transaction.atomic():
        author = Author.objects.create(name="Синтетический автор")
        recorder.record(
            actor=actor,
            action="author.created",
            entity_type="author",
            entity_id=author.pk,
            correlation_id=correlation_id,
            payload={"changed_fields": ["name"]},
        )

    event = AuditEvent.objects.get(correlation_id=correlation_id)
    assert event.action == "author.created"
    assert event.actor == actor
    assert event.entity_type == "author"
    assert event.entity_id == author.pk
    assert event.payload == {"changed_fields": ["name"]}

    with pytest.raises(AuditContractError), transaction.atomic():
        Author.objects.create(name="Откатанный автор")
        recorder.record(
            actor=actor,
            action="author.created",
            entity_type="author",
            entity_id=999,
            correlation_id=uuid4(),
            payload={"unexpected": "secret"},
        )
    assert not Author.objects.filter(name="Откатанный автор").exists()

    with pytest.raises(RuntimeError), transaction.atomic():
        Author.objects.create(name="Откат по ошибке аудита")
        raise RuntimeError("simulated audit write failure")
    assert not Author.objects.filter(name="Откат по ошибке аудита").exists()


@pytest.mark.integration
@pytest.mark.django_db
def test_audit_db_constraints_indexes_and_payload_object() -> None:
    actor = make_user(role="librarian")
    event = AuditEvent.objects.create(
        actor=actor,
        action="user.registered",
        entity_type="user",
        entity_id=actor.pk,
        correlation_id=uuid4(),
        payload={},
    )

    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_auditevent SET payload = '[]'::jsonb WHERE id = %s",
            [event.pk],
        )
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_auditevent SET action = '   ' WHERE id = %s",
            [event.pk],
        )
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_auditevent SET entity_type = '' WHERE id = %s",
            [event.pk],
        )

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT indexname
            FROM pg_indexes
            WHERE schemaname = current_schema()
              AND tablename = 'audit_auditevent'
            """
        )
        indexes = {str(row[0]) for row in cursor.fetchall()}
    assert "audit_event_occurred_id_idx" in indexes
    assert "audit_event_entity_idx" in indexes
