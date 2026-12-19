"""Structured operational JSON logging contract (NFR-OBS-01, ADR-0020).

The portable schema lives in ``docs/examples/logs/log-event.v1.schema.json``
(adapted from Sreda Media ADR 0024).  The domain audit trail lives in
PostgreSQL (``audit.AuditEvent``); these stdout JSON records are operational
logs only and never include secrets, passwords, JWTs, recovery codes, cookies,
authorization headers, request bodies, query strings or exception texts.
"""

from __future__ import annotations

import contextvars
import logging
import os
import re
import sys
from collections.abc import MutableMapping
from datetime import UTC, datetime
from typing import Any, TextIO, cast
from uuid import UUID, uuid4, uuid7

import structlog

_correlation_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "library_correlation_id",
    default=None,
)
_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "library_request_id",
    default=None,
)

_EVENT_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)?$")
_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
_DEFAULT_OPERATIONS = {
    "request_finished": "http_request",
    "audit.event": "record_audit_event",
    "log_record": "log",
}
_DEFAULT_COMPONENT = "library"

_log_environment = "development"
_log_release = "dev"
_log_component = _DEFAULT_COMPONENT

_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+\S+")
_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)(password|passwd|token|secret|cookie|authorization|recovery[_-]?code)"
    r"\s*[=:]\s*[^\s,;]+"
)

_SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "token",
    "secret",
    "cookie",
    "authorization",
    "csrf",
    "jwt",
    "recovery_code",
    "recoverycode",
    "issued_code",
    "code_hash",
    "username",
    "email",
    "phone",
    "passport",
    "dsn",
    "api_key",
    "apikey",
)


class _StdoutProxy:
    """Text stream facade that always targets the current ``sys.stdout``."""

    def write(self, data: str) -> int:
        stream = sys.stdout
        if stream is None or getattr(stream, "closed", False):
            return len(data)
        return stream.write(data)

    def flush(self) -> None:
        stream = sys.stdout
        if stream is not None and not getattr(stream, "closed", False):
            stream.flush()


_STDOUT_PROXY = cast(TextIO, _StdoutProxy())


class DynamicStdoutHandler(logging.StreamHandler[TextIO]):
    """Stream handler that always writes to the current ``sys.stdout``."""

    def __init__(self, stream: TextIO | None = None) -> None:
        super().__init__(sys.stdout if stream is None else stream)

    def emit(self, record: logging.LogRecord) -> None:
        stream = sys.stdout
        if stream is None or getattr(stream, "closed", False):
            stream = _STDOUT_PROXY
        self.stream = stream
        super().emit(record)


def get_correlation_id() -> str | None:
    return _correlation_id.get()


def set_correlation_id(value: str | None) -> contextvars.Token[str | None]:
    return _correlation_id.set(value)


def reset_correlation_id(token: contextvars.Token[str | None]) -> None:
    _correlation_id.reset(token)


def current_correlation_id() -> UUID:
    """Return the active request correlation UUID or a fresh one outside HTTP."""

    raw = get_correlation_id()
    if raw:
        try:
            return UUID(raw)
        except ValueError:
            pass
    return uuid4()


def get_request_id() -> str | None:
    return _request_id.get()


def set_request_id(value: str | None) -> contextvars.Token[str | None]:
    return _request_id.set(value)


def reset_request_id(token: contextvars.Token[str | None]) -> None:
    _request_id.reset(token)


def new_request_id() -> str:
    """Generate a server-side lowercase UUIDv7 request identifier."""

    return str(uuid7())


def _nonempty(value: object) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            return stripped
    return None


def _is_sensitive_key(key: object) -> bool:
    lowered = str(key).strip().lower().replace("-", "_")
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _scrub_text(value: str) -> str:
    redacted = _JWT_RE.sub("[redacted]", value)
    redacted = _BEARER_RE.sub("[redacted]", redacted)
    return _SECRET_ASSIGNMENT_RE.sub("[redacted]", redacted)


def _scrub_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 6:
        return "[truncated]"
    if isinstance(value, str):
        return _scrub_text(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, bytes):
        return "[redacted]"
    if isinstance(value, dict):
        scrubbed: dict[str, Any] = {}
        for key, item in cast(dict[object, object], value).items():
            if _is_sensitive_key(key):
                continue
            scrubbed[str(key)] = _scrub_value(item, depth=depth + 1)
        return scrubbed
    if isinstance(value, (list, tuple, set, frozenset)):
        return [
            _scrub_value(item, depth=depth + 1)
            for item in cast(list[object] | tuple[object, ...] | set[object], value)
        ]
    return _scrub_text(str(value))


def _normalize_contract(
    logger: Any,
    method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    """Ensure every record follows the portable v1 event contract."""

    del logger
    record = event_dict.get("_record")
    event_dict.pop("exc_info", None)
    event_dict.pop("stack_info", None)
    event_dict.pop("exception", None)

    raw_event = event_dict.get("event")
    if isinstance(raw_event, str) and _EVENT_RE.fullmatch(raw_event):
        event = raw_event
    else:
        if isinstance(raw_event, str) and raw_event.strip():
            event_dict.setdefault("message", raw_event)
        event = "log_record"
    event_dict["event"] = event

    raw_level = event_dict.get("level")
    if not (isinstance(raw_level, str) and raw_level.strip()):
        record_level = getattr(record, "levelname", None)
        raw_level = record_level if isinstance(record_level, str) else method_name
    level = raw_level.strip().upper()
    if level not in _LEVELS:
        level = "INFO"
    event_dict["level"] = level

    logger_name = event_dict.get("logger")
    if not (isinstance(logger_name, str) and logger_name.strip()):
        record_name = getattr(record, "name", None)
        if isinstance(record_name, str) and record_name.strip():
            event_dict["logger"] = record_name

    component = event_dict.get("component")
    if not (isinstance(component, str) and component.strip()):
        event_dict["component"] = _log_component
    operation = event_dict.get("operation")
    if not (isinstance(operation, str) and operation.strip()):
        event_dict["operation"] = _DEFAULT_OPERATIONS.get(event, "log")
    outcome = event_dict.get("outcome")
    if not (isinstance(outcome, str) and outcome.strip()):
        event_dict["outcome"] = (
            "failure" if level in {"WARNING", "ERROR", "CRITICAL"} else "success"
        )
    event_dict["environment"] = _log_environment
    event_dict["release"] = _log_release
    return event_dict


def _add_context_ids(
    logger: Any,
    method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    del logger, method_name
    request_obj = event_dict.pop("request", None)
    if not event_dict.get("correlation_id"):
        value = get_correlation_id()
        if not value and request_obj is not None:
            request_value = getattr(request_obj, "correlation_id", None)
            if request_value is not None:
                value = str(request_value)
        if value:
            event_dict["correlation_id"] = str(value)
    if not event_dict.get("request_id"):
        request_id = get_request_id()
        if request_id:
            event_dict["request_id"] = request_id
    return event_dict


def _add_timestamp(
    logger: Any,
    method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    del logger, method_name
    if "timestamp" not in event_dict:
        timestamp = datetime.now(UTC).isoformat(timespec="milliseconds")
        event_dict["timestamp"] = timestamp.replace("+00:00", "Z")
    return event_dict


def _redact_sensitive(
    logger: Any,
    method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    del logger, method_name
    scrubbed = _scrub_value(dict(event_dict))
    assert isinstance(scrubbed, dict)
    return cast(MutableMapping[str, Any], scrubbed)


def build_contract_formatter() -> structlog.stdlib.ProcessorFormatter:
    """Build the shared structlog/stdlib JSON formatter."""

    processors: list[Any] = [
        _normalize_contract,
        _add_context_ids,
        _add_timestamp,
        structlog.stdlib.ProcessorFormatter.remove_processors_meta,
        _redact_sensitive,
        structlog.processors.JSONRenderer(sort_keys=True),
    ]
    return structlog.stdlib.ProcessorFormatter(
        processors=processors,
        keep_exc_info=False,
        keep_stack_info=False,
    )


def configure_structlog() -> None:
    """Route structlog records through stdlib logging and the shared formatter."""

    structlog.configure(
        processors=[
            structlog.stdlib.add_log_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )


def _numeric_level(level: str) -> int:
    return getattr(logging, str(level).upper(), logging.INFO)


def build_logging_config(log_level: str) -> dict[str, Any]:
    """Build Django ``LOGGING`` dict: one JSON contract object per line on stdout."""

    level = _numeric_level(log_level)
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "contract": {
                "()": "config.logging.build_contract_formatter",
            }
        },
        "handlers": {
            "stdout": {
                "class": "config.logging.DynamicStdoutHandler",
                "formatter": "contract",
                "level": level,
            }
        },
        "root": {"handlers": ["stdout"], "level": level},
        "loggers": {
            "django": {"handlers": ["stdout"], "level": level, "propagate": False},
            "django.server": {"handlers": ["stdout"], "level": level, "propagate": False},
            "django.request": {"handlers": ["stdout"], "level": level, "propagate": False},
        },
    }


def configure_logging(
    level: str = "INFO",
    *,
    environment: str | None = None,
    release: str | None = None,
    component: str | None = None,
) -> None:
    """Configure structlog and stdlib logging to emit contract JSON lines."""

    global _log_environment, _log_release, _log_component
    _log_environment = (
        _nonempty(environment) or _nonempty(os.environ.get("APP_ENVIRONMENT")) or "development"
    )
    _log_release = _nonempty(release) or _nonempty(os.environ.get("APP_RELEASE_SHA")) or "dev"
    _log_component = _nonempty(component) or _DEFAULT_COMPONENT
    numeric_level = _numeric_level(level)
    configure_structlog()

    root = logging.getLogger()
    root.setLevel(numeric_level)
    handler: DynamicStdoutHandler | None = None
    for existing in root.handlers:
        if isinstance(existing, DynamicStdoutHandler):
            handler = existing
            break
    if handler is None:
        handler = DynamicStdoutHandler()
        root.addHandler(handler)
    handler.setLevel(numeric_level)
    handler.setFormatter(build_contract_formatter())


__all__ = [
    "DynamicStdoutHandler",
    "build_contract_formatter",
    "build_logging_config",
    "configure_logging",
    "configure_structlog",
    "current_correlation_id",
    "get_correlation_id",
    "get_request_id",
    "new_request_id",
    "reset_correlation_id",
    "reset_request_id",
    "set_correlation_id",
    "set_request_id",
]
