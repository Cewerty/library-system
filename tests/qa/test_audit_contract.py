from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
from django.db import IntegrityError, connection, transaction

import audit.contracts as audit_contracts
from accounts.models import User
from audit.contracts import AuditContractError, validate_audit_payload
from audit.models import AuditEvent
from audit.recorder import DjangoAuditRecorder, FakeAuditRecorder
from tests.qa.fixtures.clocks import CLUB_TZ
from tests.qa.fixtures.identities import QaIdentities


class QaAuditContractError(ValueError):
    """Independent QA audit schema/envelope violation."""


_QA_COPY_STATUSES = frozenset({"OK", "DAMAGED", "LOST", "WRITTEN_OFF"})
_QA_DATE_RE = re.compile(r"^\d{2}-\d{2}-\d{4}$")
_QA_DATETIME_RE = re.compile(r"^\d{2}-\d{2}-\d{4} \d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})$")
_QA_SECRET_KEYS = frozenset(
    {
        "password",
        "password_hash",
        "token",
        "access_token",
        "refresh_token",
        "jwt",
        "secret",
        "code",
        "recovery_code",
        "csrf_token",
    }
)

# Independently transcribed from ADR-0009 / SPEC AC-AUDIT-01, not generated
# from audit.contracts.AUDIT_SCHEMAS.
QA_AUDIT_SCHEMAS: dict[str, dict[str, str]] = {
    "user.registered": {},
    "user.recovery_code_issued": {},
    "user.recovery_completed": {},
    "user.profile_updated": {"changed_fields": "changed_fields"},
    "user.roles_changed": {
        "roles_before": "str_list",
        "roles_after": "str_list",
    },
    "user.deactivated": {
        "is_active_before": "bool",
        "is_active_after": "bool",
    },
    "user.reactivated": {
        "is_active_before": "bool",
        "is_active_after": "bool",
    },
    "author.created": {"changed_fields": "changed_fields"},
    "author.updated": {"changed_fields": "changed_fields"},
    "author.archived": {
        "archived_at_before": "optional_datetime",
        "archived_at_after": "optional_datetime",
    },
    "author.restored": {
        "archived_at_before": "optional_datetime",
        "archived_at_after": "optional_datetime",
    },
    "category.created": {"changed_fields": "changed_fields"},
    "category.updated": {"changed_fields": "changed_fields"},
    "category.archived": {
        "archived_at_before": "optional_datetime",
        "archived_at_after": "optional_datetime",
    },
    "category.restored": {
        "archived_at_before": "optional_datetime",
        "archived_at_after": "optional_datetime",
    },
    "book.created": {"changed_fields": "changed_fields"},
    "book.updated": {"changed_fields": "changed_fields"},
    "book.archived": {
        "archived_at_before": "optional_datetime",
        "archived_at_after": "optional_datetime",
    },
    "book.restored": {
        "archived_at_before": "optional_datetime",
        "archived_at_after": "optional_datetime",
    },
    "book_copy.created": {"changed_fields": "changed_fields"},
    "book_copy.updated": {"changed_fields": "changed_fields"},
    "book_copy.archived": {
        "archived_at_before": "optional_datetime",
        "archived_at_after": "optional_datetime",
    },
    "book_copy.restored": {
        "archived_at_before": "optional_datetime",
        "archived_at_after": "optional_datetime",
    },
    "book_copy.status_changed": {
        "status_before": "copy_status",
        "status_after": "copy_status",
    },
    "loan.issued": {
        "reader_id": "positive_int",
        "copy_id": "positive_int",
        "issued_at": "datetime",
        "due_date": "date",
    },
    "loan.returned": {
        "reader_id": "positive_int",
        "copy_id": "positive_int",
        "closed_at": "datetime",
        "copy_status_before": "copy_status",
        "copy_status_after": "copy_status",
    },
    "loan.lost": {
        "reader_id": "positive_int",
        "copy_id": "positive_int",
        "closed_at": "datetime",
        "copy_status_before": "copy_status",
        "copy_status_after": "copy_status",
    },
    "loan.cancelled": {
        "reader_id": "positive_int",
        "copy_id": "positive_int",
        "closed_at": "datetime",
        "reason": "nonempty_trimmed_str",
    },
    "loan.return_reversal": {
        "reader_id": "positive_int",
        "copy_id": "positive_int",
        "closed_at_before": "datetime",
        "reason": "nonempty_trimmed_str",
    },
}

QA_SAMPLE_DATETIME = "16-12-2026 15:00:00+05:00"
QA_SAMPLE_DATETIME_Z = "16-12-2026 10:00:00Z"
QA_SAMPLE_DATE = "16-12-2026"


@dataclass(frozen=True, slots=True)
class QaAuditEvent:
    actor_id: int | None
    action: str
    entity_type: str
    entity_id: int
    occurred_at: datetime
    correlation_id: UUID
    payload: object


def _is_nonempty_trimmed_str(value: object) -> bool:
    return isinstance(value, str) and value != "" and value == value.strip()


def _is_str_list(value: object) -> bool:
    if not isinstance(value, list):
        return False
    items = cast("list[object]", value)
    if not all(_is_nonempty_trimmed_str(item) for item in items):
        return False
    strings = [cast(str, item) for item in items]
    return len(set(strings)) == len(strings)


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_bool(value: object) -> bool:
    return isinstance(value, bool)


def _is_date(value: object) -> bool:
    if not isinstance(value, str) or _QA_DATE_RE.match(value) is None:
        return False
    try:
        datetime.strptime(value, "%d-%m-%Y")
    except ValueError:
        return False
    return True


def _is_datetime(value: object) -> bool:
    if not isinstance(value, str) or _QA_DATETIME_RE.match(value) is None:
        return False
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        datetime.strptime(normalized, "%d-%m-%Y %H:%M:%S%z")
    except ValueError:
        return False
    return True


def _is_copy_status(value: object) -> bool:
    return isinstance(value, str) and value in _QA_COPY_STATUSES


def _is_secret_key(key: str) -> bool:
    lowered = key.casefold()
    if lowered in _QA_SECRET_KEYS:
        return True
    return any(token in lowered for token in ("password", "secret", "token", "jwt", "csrf"))


def _valid_field(kind: str, value: object) -> bool:
    if kind == "nonempty_trimmed_str":
        return _is_nonempty_trimmed_str(value)
    if kind == "changed_fields" or kind == "str_list":
        return _is_str_list(value)
    if kind == "positive_int":
        return _is_positive_int(value)
    if kind == "bool":
        return _is_bool(value)
    if kind == "date":
        return _is_date(value)
    if kind == "datetime":
        return _is_datetime(value)
    if kind == "optional_datetime":
        return value is None or _is_datetime(value)
    if kind == "copy_status":
        return _is_copy_status(value)
    raise AssertionError(f"Unknown QA field kind: {kind}")


def qa_validate_audit_payload(action: str, payload: object) -> None:
    if not isinstance(payload, Mapping):
        raise QaAuditContractError("audit payload must be a JSON object.")
    raw_payload = cast(Mapping[object, object], payload)
    for key in raw_payload:
        if not isinstance(key, str):
            raise QaAuditContractError("audit payload keys must be strings.")
        if _is_secret_key(key):
            raise QaAuditContractError(f"Forbidden secret field in audit payload: {key!r}")

    schema = QA_AUDIT_SCHEMAS.get(action)
    if schema is None:
        raise QaAuditContractError(f"Unknown audit action: {action!r}")

    object_payload = cast(Mapping[str, object], payload)
    provided = set(object_payload)
    expected = set(schema)
    if provided != expected:
        missing = sorted(expected - provided)
        extra = sorted(provided - expected)
        raise QaAuditContractError(
            f"Audit payload keys mismatch for {action}: missing={missing}, extra={extra}"
        )
    for key, kind in schema.items():
        if not _valid_field(kind, object_payload[key]):
            raise QaAuditContractError(f"Invalid audit payload field {action}.{key}")


def qa_validate_audit_event(event: QaAuditEvent) -> None:
    qa_validate_audit_payload(event.action, event.payload)
    if not _is_nonempty_trimmed_str(event.entity_type):
        raise QaAuditContractError("entity_type must be a non-empty trimmed string.")
    if not _is_positive_int(event.entity_id):
        raise QaAuditContractError("entity_id must be a positive integer.")
    if event.occurred_at.tzinfo is None or event.occurred_at.utcoffset() is None:
        raise QaAuditContractError("occurred_at must be timezone-aware.")
    if event.action == "user.registered":
        if event.actor_id is None or not _is_positive_int(event.actor_id):
            raise QaAuditContractError("user.registered requires a non-null actor_id.")
        if event.actor_id != event.entity_id:
            raise QaAuditContractError("user.registered actor_id must equal entity_id.")


def qa_sample_payload(action: str) -> dict[str, object]:
    if action in {
        "user.registered",
        "user.recovery_code_issued",
        "user.recovery_completed",
    }:
        return {}
    if action == "user.profile_updated" or action.endswith((".created", ".updated")):
        return {"changed_fields": ["title"]}
    if action == "user.roles_changed":
        return {"roles_before": ["reader"], "roles_after": ["librarian"]}
    if action in {"user.deactivated", "user.reactivated"}:
        return {"is_active_before": True, "is_active_after": False}
    if action.endswith((".archived", ".restored")):
        return {"archived_at_before": None, "archived_at_after": QA_SAMPLE_DATETIME}
    if action == "book_copy.status_changed":
        return {"status_before": "OK", "status_after": "DAMAGED"}
    if action == "loan.issued":
        return {
            "reader_id": 1,
            "copy_id": 2,
            "issued_at": QA_SAMPLE_DATETIME,
            "due_date": QA_SAMPLE_DATE,
        }
    if action in {"loan.returned", "loan.lost"}:
        return {
            "reader_id": 1,
            "copy_id": 2,
            "closed_at": QA_SAMPLE_DATETIME,
            "copy_status_before": "OK",
            "copy_status_after": "OK",
        }
    if action == "loan.cancelled":
        return {
            "reader_id": 1,
            "copy_id": 2,
            "closed_at": QA_SAMPLE_DATETIME,
            "reason": "QA cancellation reason",
        }
    if action == "loan.return_reversal":
        return {
            "reader_id": 1,
            "copy_id": 2,
            "closed_at_before": QA_SAMPLE_DATETIME,
            "reason": "QA return reversal reason",
        }
    raise AssertionError(f"QA sample missing for action {action!r}")


def assert_both_reject(action: str, payload: object) -> None:
    with pytest.raises(QaAuditContractError):
        qa_validate_audit_payload(action, payload)
    with pytest.raises(AuditContractError):
        validate_audit_payload(action, cast(Mapping[str, object], payload))


@pytest.mark.unit
def test_qa_allowlist_matches_documented_action_and_field_sets() -> None:
    assert set(audit_contracts.AUDIT_SCHEMAS) == set(QA_AUDIT_SCHEMAS)
    for action, fields in QA_AUDIT_SCHEMAS.items():
        assert set(audit_contracts.AUDIT_SCHEMAS[action]) == set(fields), action


@pytest.mark.unit
@pytest.mark.parametrize("action", sorted(QA_AUDIT_SCHEMAS))
def test_valid_payloads_pass_qa_and_production_validators(action: str) -> None:
    payload = qa_sample_payload(action)
    qa_validate_audit_payload(action, payload)
    validate_audit_payload(action, payload)

    recorder = FakeAuditRecorder()
    event = recorder.record(
        actor=None,
        action=action,
        entity_type="user",
        entity_id=1,
        correlation_id=uuid4(),
        payload=payload,
    )
    assert event.action == action
    assert event.payload == payload
    assert len(recorder.records) == 1


@pytest.mark.unit
def test_z_and_offset_audit_datetimes_are_both_valid() -> None:
    for value in (QA_SAMPLE_DATETIME, QA_SAMPLE_DATETIME_Z):
        payload = {**qa_sample_payload("loan.issued"), "issued_at": value}
        qa_validate_audit_payload("loan.issued", payload)
        validate_audit_payload("loan.issued", payload)


@pytest.mark.unit
def test_qa_validator_does_not_depend_on_production_schema_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(audit_contracts, "AUDIT_SCHEMAS", {})
    qa_validate_audit_payload("loan.issued", qa_sample_payload("loan.issued"))
    with pytest.raises(QaAuditContractError):
        qa_validate_audit_payload("loan.issued", {"reader_id": 1})
    with pytest.raises(QaAuditContractError):
        qa_validate_audit_payload("unknown.action", {})


@pytest.mark.unit
def test_unknown_action_rejected_by_both_validators() -> None:
    assert_both_reject("unknown.action", {})


@pytest.mark.unit
@pytest.mark.parametrize(
    ("action", "payload"),
    [
        pytest.param(
            "loan.issued",
            {**qa_sample_payload("loan.issued"), "extra": "not-allowed"},
            id="extra-field",
        ),
        pytest.param(
            "loan.issued",
            {
                key: value
                for key, value in qa_sample_payload("loan.issued").items()
                if key != "due_date"
            },
            id="missing-field",
        ),
        pytest.param(
            "loan.issued",
            {**qa_sample_payload("loan.issued"), "reader_id": "1"},
            id="string-id",
        ),
        pytest.param(
            "loan.issued",
            {**qa_sample_payload("loan.issued"), "copy_id": "2"},
            id="string-copy-id",
        ),
        pytest.param(
            "loan.issued",
            {**qa_sample_payload("loan.issued"), "reader_id": True},
            id="boolean-id",
        ),
        pytest.param(
            "loan.issued",
            {**qa_sample_payload("loan.issued"), "copy_id": False},
            id="boolean-copy-id",
        ),
        pytest.param(
            "loan.issued",
            {**qa_sample_payload("loan.issued"), "reader_id": 0},
            id="zero-id",
        ),
        pytest.param(
            "loan.issued",
            {**qa_sample_payload("loan.issued"), "copy_id": 0},
            id="zero-copy-id",
        ),
        pytest.param(
            "loan.issued",
            {**qa_sample_payload("loan.issued"), "reader_id": None},
            id="null-id",
        ),
        pytest.param(
            "loan.issued",
            {**qa_sample_payload("loan.issued"), "issued_at": "16-12-2026 15:00:00"},
            id="datetime-without-offset",
        ),
        pytest.param(
            "user.profile_updated",
            {"changed_fields": ["title", "title"]},
            id="duplicate-changed-fields",
        ),
        pytest.param(
            "user.profile_updated",
            {"changed_fields": [" title "]},
            id="untrimmed-changed-field",
        ),
        pytest.param(
            "loan.issued",
            {**qa_sample_payload("loan.issued"), "due_date": "2026-12-16"},
            id="iso-date-not-ddmmyyyy",
        ),
    ],
)
def test_invalid_payloads_rejected_by_both_validators(action: str, payload: object) -> None:
    assert_both_reject(action, payload)


@pytest.mark.unit
@pytest.mark.parametrize(
    "secret_key",
    [
        "password",
        "password_hash",
        "token",
        "access_token",
        "refresh_token",
        "jwt",
        "secret",
        "code",
        "recovery_code",
        "csrf_token",
    ],
)
def test_forbidden_secret_fields_rejected(secret_key: str) -> None:
    payload = {**qa_sample_payload("user.profile_updated"), secret_key: "synthetic-secret"}
    assert_both_reject("user.profile_updated", payload)


@pytest.mark.unit
def test_json_array_instead_of_object_is_rejected() -> None:
    for payload in ([], ["changed_fields"], [{"changed_fields": ["title"]}]):
        with pytest.raises(QaAuditContractError):
            qa_validate_audit_payload("user.profile_updated", payload)

    # Production validator also must not accept a JSON array as a payload.
    for payload in ([], ["changed_fields"]):
        with pytest.raises((AuditContractError, TypeError)):
            validate_audit_payload(
                "user.profile_updated",
                cast(Mapping[str, object], payload),
            )


@pytest.mark.unit
def test_user_registered_schema_compatible_with_required_non_null_actor() -> None:
    payload = qa_sample_payload("user.registered")
    assert payload == {}
    qa_validate_audit_payload("user.registered", payload)
    validate_audit_payload("user.registered", payload)

    event = QaAuditEvent(
        actor_id=42,
        action="user.registered",
        entity_type="user",
        entity_id=42,
        occurred_at=datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
        correlation_id=uuid4(),
        payload=payload,
    )
    qa_validate_audit_event(event)
    with pytest.raises(QaAuditContractError):
        qa_validate_audit_event(replace(event, actor_id=None))
    with pytest.raises(QaAuditContractError):
        qa_validate_audit_event(replace(event, actor_id=7))


@pytest.mark.integration
@pytest.mark.django_db
def test_user_registered_recorder_persists_actor_equal_to_entity(
    qa_identities: QaIdentities,
) -> None:
    user: User = qa_identities.no_role
    recorder = DjangoAuditRecorder()
    correlation_id = uuid4()
    occurred_at = datetime(2026, 12, 16, 10, 0, tzinfo=CLUB_TZ)

    event = recorder.record(
        actor=user,
        action="user.registered",
        entity_type="user",
        entity_id=int(user.pk),
        correlation_id=correlation_id,
        payload={},
        occurred_at=occurred_at,
    )
    stored = AuditEvent.objects.get(pk=event.pk)
    assert stored.actor_id is not None
    assert stored.actor_id == user.pk
    assert stored.actor_id == stored.entity_id
    assert stored.action == "user.registered"
    assert stored.payload == {}
    assert stored.occurred_at == occurred_at
    assert stored.correlation_id == correlation_id

    qa_validate_audit_event(
        QaAuditEvent(
            actor_id=stored.actor_id,
            action=stored.action,
            entity_type=stored.entity_type,
            entity_id=stored.entity_id,
            occurred_at=stored.occurred_at,
            correlation_id=stored.correlation_id,
            payload=stored.payload,
        )
    )


@pytest.mark.integration
@pytest.mark.django_db
def test_audit_database_rejects_json_array_payload_in_savepoint(
    qa_identities: QaIdentities,
) -> None:
    user = qa_identities.r1
    with (
        pytest.raises(IntegrityError) as exc_info,
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "INSERT INTO audit_auditevent "
            "(actor_id, action, entity_type, entity_id, occurred_at, "
            "correlation_id, payload) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)",
            [
                user.pk,
                "user.registered",
                "user",
                user.pk,
                datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
                uuid4(),
                "[]",
            ],
        )
    cause = exc_info.value.__cause__
    assert cause is not None
    assert getattr(cause, "sqlstate", None) == "23514" or getattr(cause, "pgcode", None) == "23514"
