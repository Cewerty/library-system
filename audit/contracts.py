from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import date, datetime
from typing import Protocol, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from django.contrib.auth.base_user import AbstractBaseUser

from audit.models import AuditEvent

CLUB_TIME_ZONE = "Asia/Yekaterinburg"
CLUB_TZ = ZoneInfo(CLUB_TIME_ZONE)

_DATE_RE = re.compile(r"^\d{2}-\d{2}-\d{4}$")
_DATETIME_RE = re.compile(r"^\d{2}-\d{2}-\d{4} \d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})$")

_COPY_STATUSES = frozenset({"OK", "DAMAGED", "LOST", "WRITTEN_OFF"})

Validator = Callable[[object], bool]


class AuditContractError(ValueError):
    """Payload/action violates the explicit AuditRecorder schema."""


def format_audit_date(value: date) -> str:
    return value.strftime("%d-%m-%Y")


def format_audit_datetime(value: datetime) -> str:
    local = value.astimezone(CLUB_TZ)
    base = local.strftime("%d-%m-%Y %H:%M:%S")
    offset = local.utcoffset()
    if offset is None:
        return f"{base}+00:00"
    total_seconds = int(offset.total_seconds())
    sign = "+" if total_seconds >= 0 else "-"
    total_seconds = abs(total_seconds)
    hours, remainder = divmod(total_seconds, 3600)
    minutes = remainder // 60
    return f"{base}{sign}{hours:02d}:{minutes:02d}"


def _is_nonempty_trimmed_str(value: object) -> bool:
    return isinstance(value, str) and value != "" and value == value.strip()


def _is_str_list(value: object) -> bool:
    if not isinstance(value, list):
        return False
    items = cast("list[object]", value)
    if not all(_is_nonempty_trimmed_str(item) for item in items):
        return False
    string_items = [cast(str, item) for item in items]
    return len(set(string_items)) == len(string_items)


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_bool(value: object) -> bool:
    return isinstance(value, bool)


def _is_date(value: object) -> bool:
    if not isinstance(value, str) or _DATE_RE.match(value) is None:
        return False
    try:
        datetime.strptime(value, "%d-%m-%Y").date()
    except ValueError:
        return False
    return True


def _is_datetime(value: object) -> bool:
    if not isinstance(value, str) or _DATETIME_RE.match(value) is None:
        return False
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        datetime.strptime(normalized, "%d-%m-%Y %H:%M:%S%z")
    except ValueError:
        return False
    return True


def _is_optional_datetime(value: object) -> bool:
    return value is None or _is_datetime(value)


def _is_copy_status(value: object) -> bool:
    return isinstance(value, str) and value in _COPY_STATUSES


def _changed_fields_schema() -> dict[str, Validator]:
    return {"changed_fields": _is_str_list}


def _archived_schema() -> dict[str, Validator]:
    return {
        "archived_at_before": _is_optional_datetime,
        "archived_at_after": _is_optional_datetime,
    }


def _empty_schema() -> dict[str, Validator]:
    return {}


def _deactivation_schema() -> dict[str, Validator]:
    return {"is_active_before": _is_bool, "is_active_after": _is_bool}


def _roles_schema() -> dict[str, Validator]:
    return {"roles_before": _is_str_list, "roles_after": _is_str_list}


def _loan_issued_schema() -> dict[str, Validator]:
    return {
        "reader_id": _is_positive_int,
        "copy_id": _is_positive_int,
        "issued_at": _is_datetime,
        "due_date": _is_date,
    }


def _loan_closed_schema() -> dict[str, Validator]:
    return {
        "reader_id": _is_positive_int,
        "copy_id": _is_positive_int,
        "closed_at": _is_datetime,
        "copy_status_before": _is_copy_status,
        "copy_status_after": _is_copy_status,
    }


def _loan_cancelled_schema() -> dict[str, Validator]:
    return {
        "reader_id": _is_positive_int,
        "copy_id": _is_positive_int,
        "closed_at": _is_datetime,
        "reason": _is_nonempty_trimmed_str,
    }


def _loan_reversal_schema() -> dict[str, Validator]:
    return {
        "reader_id": _is_positive_int,
        "copy_id": _is_positive_int,
        "closed_at_before": _is_datetime,
        "reason": _is_nonempty_trimmed_str,
    }


AUDIT_SCHEMAS: dict[str, dict[str, Validator]] = {
    "user.registered": _empty_schema(),
    "user.recovery_code_issued": _empty_schema(),
    "user.recovery_completed": _empty_schema(),
    "user.profile_updated": _changed_fields_schema(),
    "user.roles_changed": _roles_schema(),
    "user.deactivated": _deactivation_schema(),
    "user.reactivated": _deactivation_schema(),
    "author.created": _changed_fields_schema(),
    "author.updated": _changed_fields_schema(),
    "author.archived": _archived_schema(),
    "author.restored": _archived_schema(),
    "category.created": _changed_fields_schema(),
    "category.updated": _changed_fields_schema(),
    "category.archived": _archived_schema(),
    "category.restored": _archived_schema(),
    "book.created": _changed_fields_schema(),
    "book.updated": _changed_fields_schema(),
    "book.archived": _archived_schema(),
    "book.restored": _archived_schema(),
    "book_copy.created": _changed_fields_schema(),
    "book_copy.updated": _changed_fields_schema(),
    "book_copy.archived": _archived_schema(),
    "book_copy.restored": _archived_schema(),
    "book_copy.status_changed": {
        "status_before": _is_copy_status,
        "status_after": _is_copy_status,
    },
    "loan.issued": _loan_issued_schema(),
    "loan.returned": _loan_closed_schema(),
    "loan.lost": _loan_closed_schema(),
    "loan.cancelled": _loan_cancelled_schema(),
    "loan.return_reversal": _loan_reversal_schema(),
}


def validate_audit_payload(action: str, payload: Mapping[str, object]) -> None:
    """Validate action and exact payload schema before any AuditEvent write."""

    schema = AUDIT_SCHEMAS.get(action)
    if schema is None:
        raise AuditContractError(f"unknown audit action: {action!r}")
    expected_keys = set(schema)
    provided_keys = set(payload)
    if provided_keys != expected_keys:
        missing = sorted(expected_keys - provided_keys)
        extra = sorted(provided_keys - expected_keys)
        raise AuditContractError(
            f"audit payload keys mismatch for {action}: missing={missing}, extra={extra}"
        )
    for key, validator in schema.items():
        if not validator(payload[key]):
            raise AuditContractError(f"invalid audit payload field {action}.{key}")


class AuditRecorder(Protocol):
    """Synchronous recorder writing AuditEvent in the caller's transaction."""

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
    ) -> AuditEvent: ...
