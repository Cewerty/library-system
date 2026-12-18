"""Operational JSON logging (NFR-OBS-01) with request correlation IDs.

The domain audit trail lives in PostgreSQL (``audit.AuditEvent``); these
stdout JSON records are operational logs only and never include secrets,
passwords, JWTs, recovery codes, cookies or authorization headers.
"""

from __future__ import annotations

import contextvars
import logging
import re
import sys
from collections.abc import MutableMapping
from typing import Any, TextIO, cast
from uuid import UUID, uuid4

import structlog

_correlation_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "library_correlation_id",
    default=None,
)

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
)

_CONFIGURED_MARKER = "_library_logging_configured"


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


class _DynamicStdoutHandler(logging.StreamHandler[TextIO]):
    """Stream handler that always writes to the current ``sys.stdout``."""

    def __init__(self) -> None:
        super().__init__(sys.stdout)

    def emit(self, record: logging.LogRecord) -> None:
        self.stream = sys.stdout
        if getattr(self.stream, "closed", False):
            self.stream = _STDOUT_PROXY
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


def _add_correlation_id(
    logger: Any,
    method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    del logger, method_name
    request_obj = event_dict.pop("request", None)
    existing = event_dict.get("correlation_id")
    value = existing if existing else get_correlation_id()
    if not value and request_obj is not None:
        value = getattr(request_obj, "correlation_id", None)
    if value:
        event_dict["correlation_id"] = str(value)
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


def configure_logging(level: str = "INFO") -> None:
    """Configure structlog and stdlib logging to emit JSON lines to stdout."""

    numeric_level = getattr(logging, str(level).upper(), logging.INFO)
    structlog.configure(
        processors=[
            _add_correlation_id,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _redact_sensitive,
            structlog.processors.JSONRenderer(sort_keys=True),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        logger_factory=structlog.PrintLoggerFactory(file=_STDOUT_PROXY),
        cache_logger_on_first_use=False,
    )

    root = logging.getLogger()
    root.setLevel(numeric_level)
    handler: _DynamicStdoutHandler | None = None
    for existing in root.handlers:
        if getattr(existing, _CONFIGURED_MARKER, False):
            handler = cast(_DynamicStdoutHandler, existing)
            break
    if handler is None:
        handler = _DynamicStdoutHandler()
        setattr(handler, _CONFIGURED_MARKER, True)
        root.addHandler(handler)
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=[
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _add_correlation_id,
            _redact_sensitive,
        ],
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(sort_keys=True),
        ],
    )
    handler.setFormatter(formatter)


__all__ = [
    "configure_logging",
    "current_correlation_id",
    "get_correlation_id",
    "reset_correlation_id",
    "set_correlation_id",
]
