#!/usr/bin/env python3
"""Validate JSONL log examples against the library structured logging contract.

Adapted from the portable Sreda Media ADR 0024 checker; works without an
external JSON Schema package, mirroring the rules in
docs/examples/logs/log-event.v1.schema.json (ADR-0020).
"""

from __future__ import annotations

import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "docs" / "examples" / "logs"
LIBRARY_EXAMPLE = EXAMPLES / "library-examples.jsonl"
REQUIRED = ("event", "component", "operation", "outcome", "timestamp", "environment", "release")
EVENT_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)?$")
REQUEST_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[47][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
CORRELATION_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
SENSITIVE = (
    "token",
    "password",
    "passwd",
    "secret",
    "authorization",
    "cookie",
    "csrf",
    "jwt",
    "dsn",
    "username",
    "email",
    "phone",
    "recovery_code",
    "recoverycode",
    "issued_code",
    "code_hash",
    "api_key",
    "apikey",
)


def sensitive_keys(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            key_text = str(key)
            if any(word in key_text.lower().replace("-", "_") for word in SENSITIVE):
                found.append(key_text)
            found.extend(sensitive_keys(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(sensitive_keys(item))
    return found


def check_record(record: dict[str, Any], *, library: bool) -> list[str]:
    errors: list[str] = []
    for field in REQUIRED:
        value = record.get(field)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{field}: требуется непустая строка")

    event = record.get("event")
    if isinstance(event, str) and event and EVENT_RE.fullmatch(event) is None:
        errors.append("event: ожидается стабильное имя события")

    timestamp = record.get("timestamp")
    if isinstance(timestamp, str) and timestamp:
        try:
            parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError:
            errors.append("timestamp: ожидается время ISO 8601")
        else:
            if parsed.tzinfo is None:
                errors.append("timestamp: требуется часовой пояс")

    level = record.get("level")
    if level is not None and (not isinstance(level, str) or level not in LEVELS):
        errors.append("level: неизвестный уровень")

    for key in sensitive_keys(record):
        errors.append(f"{key}: поле может содержать персональные данные или секрет")

    if "elapsed_ms" in record:
        elapsed = record["elapsed_ms"]
        if isinstance(elapsed, bool) or not isinstance(elapsed, (int, float)):
            errors.append("elapsed_ms: ожидается число")
        elif not math.isfinite(elapsed) or elapsed < 0:
            errors.append("elapsed_ms: ожидается конечное неотрицательное число")

    if "status_code" in record:
        status = record["status_code"]
        if type(status) is not int or not 100 <= status <= 599:
            errors.append("status_code: ожидается целое 100..599")

    if "request_id" in record:
        request_id = record["request_id"]
        if not isinstance(request_id, str) or REQUEST_ID_RE.fullmatch(request_id) is None:
            errors.append("request_id: ожидается UUIDv4 или UUIDv7 в нижнем регистре")

    if library:
        errors.extend(check_library_record(record))
    return errors


def check_library_record(record: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    event = record.get("event")
    if event not in {"request_finished", "audit.event", "log_record", "sensitive.probe"}:
        errors.append(f"event: неизвестное событие профиля библиотеки: {event}")
    if event == "request_finished":
        for field, expected in (
            ("component", "web"),
            ("operation", "http_request"),
        ):
            if record.get(field) != expected:
                errors.append(f"{field}: ожидается {expected}")
        if record.get("outcome") not in {"success", "client_error", "server_error"}:
            errors.append("outcome: недопустимый результат HTTP-операции")
        if type(record.get("status_code")) is not int:
            errors.append("status_code: ожидается целое число")
        if "elapsed_ms" not in record:
            errors.append("elapsed_ms: обязателен для request_finished")
        request_id = record.get("request_id")
        if not isinstance(request_id, str) or REQUEST_ID_RE.fullmatch(request_id) is None:
            errors.append("request_id: обязателен для request_finished")
    elif event == "audit.event":
        if record.get("component") != "audit" or record.get("operation") != "record_audit_event":
            errors.append("component/operation: ожидается audit/record_audit_event")
        if record.get("outcome") != "success":
            errors.append("outcome: ожидается success")
    if "correlation_id" in record:
        correlation_id = record["correlation_id"]
        if (
            not isinstance(correlation_id, str)
            or CORRELATION_UUID_RE.fullmatch(correlation_id) is None
        ):
            errors.append("correlation_id: в профиле библиотеки ожидается UUID в нижнем регистре")
    return errors


def reject_constant(_value: str) -> Any:
    raise ValueError("некорректная JSON-константа")


def main() -> int:
    errors: list[str] = []
    checked = 0
    for path in sorted(EXAMPLES.glob("*.jsonl")):
        name = path.relative_to(ROOT)
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError, UnicodeError:
            errors.append(f"{name}: требуется доступный JSONL-файл в UTF-8")
            continue
        if path == LIBRARY_EXAMPLE and not any(line.strip() for line in lines):
            errors.append(f"{name}: требуется хотя бы одна запись")
        for lineno, line in enumerate(lines, 1):
            if not line.strip():
                continue
            checked += 1
            where = f"{name}:{lineno}"
            try:
                record = json.loads(line, parse_constant=reject_constant)
            except ValueError:
                errors.append(f"{where}: некорректный JSON")
                continue
            if not isinstance(record, dict):
                errors.append(f"{where}: ожидался JSON-объект")
                continue
            errors.extend(
                f"{where}: {error}"
                for error in check_record(record, library=path == LIBRARY_EXAMPLE)
            )

    for error in errors:
        print(f"FAIL: {error}", file=sys.stderr)
    if errors:
        return 1
    print(f"ok: проверено записей JSONL: {checked}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
