from __future__ import annotations

import ipaddress
import re
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import structlog
from django.conf import settings
from django.http import HttpRequest, HttpResponse

from config.logging import (
    get_correlation_id,
    get_request_id,
    new_request_id,
    reset_correlation_id,
    reset_request_id,
    set_correlation_id,
    set_request_id,
)

_request_logger = structlog.get_logger("library.request")

_DASHED_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_UNTRUSTED_FORWARDED_HEADERS = (
    "HTTP_X_FORWARDED_FOR",
    "HTTP_X_FORWARDED_PROTO",
    "HTTP_X_FORWARDED_HOST",
    "HTTP_FORWARDED",
    "HTTP_X_REAL_IP",
)

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def _valid_request_id_header(raw: str) -> str | None:
    candidate = raw.strip().lower()
    if _DASHED_UUID_RE.fullmatch(candidate) is None:
        return None
    try:
        parsed = UUID(candidate)
    except ValueError:
        return None
    if parsed.version not in (4, 7):
        return None
    return str(parsed)


def _valid_correlation_header(raw: str) -> str | None:
    """Library profile: correlation_id is the UUID shared with AuditEvent."""

    candidate = raw.strip()
    if not candidate:
        return None
    try:
        return str(UUID(candidate))
    except ValueError:
        return None


def _trusted_networks() -> list[Network]:
    networks: list[Network] = []
    for raw in getattr(settings, "TRUSTED_PROXY_CIDRS", []):
        try:
            networks.append(ipaddress.ip_network(str(raw), strict=False))
        except ValueError:
            continue
    return networks


def _is_trusted_proxy(remote_addr: str) -> bool:
    try:
        address = ipaddress.ip_address(remote_addr.strip())
    except ValueError:
        return False
    return any(address in network for network in _trusted_networks())


def _single_forwarded_ip(header_value: str) -> str | None:
    value = header_value.strip()
    if not value or "," in value or any(char.isspace() for char in value):
        return None
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def get_trusted_client_ip(request: HttpRequest) -> str | None:
    """Return the single client IP validated from trusted Caddy (or None)."""

    value: object = getattr(request, "trusted_client_ip", None)
    return value if isinstance(value, str) else None


class TrustedProxyMiddleware:
    """Accept forwarded metadata only from the trusted Caddy network peer.

    Must run before SecurityMiddleware: untrusted peer requests have all
    X-Forwarded-* metadata removed, while a trusted peer may supply exactly one
    valid IP in X-Forwarded-For and a valid X-Forwarded-Proto. Login and
    registration services fail closed (503) when get_trusted_client_ip()
    returns None (ADR-0006/ADR-0010).
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        trusted_ip: str | None = None
        remote_addr = request.META.get("REMOTE_ADDR", "")
        trusted_proxy = isinstance(remote_addr, str) and _is_trusted_proxy(remote_addr)
        if trusted_proxy:
            forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
            if isinstance(forwarded_for, str):
                trusted_ip = _single_forwarded_ip(forwarded_for)
            if trusted_ip is not None:
                request.META["HTTP_X_FORWARDED_FOR"] = trusted_ip
            else:
                request.META.pop("HTTP_X_FORWARDED_FOR", None)
            proto = request.META.get("HTTP_X_FORWARDED_PROTO")
            if proto not in {"http", "https"}:
                request.META.pop("HTTP_X_FORWARDED_PROTO", None)
        else:
            for header in _UNTRUSTED_FORWARDED_HEADERS:
                request.META.pop(header, None)
        request.__dict__["trusted_client_ip"] = trusted_ip
        request.__dict__["trusted_proxy_verified"] = trusted_proxy
        return self.get_response(request)


class RequestCorrelationMiddleware:
    """Attach request/correlation IDs and emit one contract JSON access log.

    ``X-Request-Id`` is accepted only from a verified trusted proxy and only
    as a UUIDv4/UUIDv7 with dashes; otherwise a UUIDv7 is generated server-side.
    ``X-Correlation-Id`` is accepted from any client when it is a UUID, so it
    matches the domain ``AuditEvent.correlation_id``. Only method, path
    (without query string), status and duration are logged; bodies, query
    strings, credentials, cookies and headers never reach logs.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        incoming_request_id = request.META.get("HTTP_X_REQUEST_ID")
        if getattr(request, "trusted_proxy_verified", False) and isinstance(
            incoming_request_id, str
        ):
            request_id = _valid_request_id_header(incoming_request_id) or new_request_id()
        else:
            request_id = new_request_id()
        incoming_correlation_id = request.META.get("HTTP_X_CORRELATION_ID")
        correlation_id = (
            _valid_correlation_header(incoming_correlation_id)
            if isinstance(incoming_correlation_id, str)
            else None
        ) or str(uuid4())
        correlation_token = set_correlation_id(correlation_id)
        request_token = set_request_id(request_id)
        request_any: Any = request
        request_any.correlation_id = correlation_id
        request_any.request_id = request_id
        started = time.perf_counter()
        try:
            try:
                response = self.get_response(request)
            except Exception as exc:
                self._emit(
                    level="error",
                    request=request,
                    status=500,
                    started=started,
                    outcome="server_error",
                    error_category=type(exc).__name__,
                )
                raise
            status = response.status_code
            if 500 <= status <= 599:
                level = "error"
                outcome = "server_error"
            elif 400 <= status <= 499:
                level = "info"
                outcome = "client_error"
            else:
                level = "info"
                outcome = "success"
            self._emit(
                level=level,
                request=request,
                status=status,
                started=started,
                outcome=outcome,
            )
            response["X-Request-ID"] = request_id
            response["X-Correlation-ID"] = correlation_id
            return response
        finally:
            reset_correlation_id(correlation_token)
            reset_request_id(request_token)

    def _emit(
        self,
        *,
        level: str,
        request: HttpRequest,
        status: int,
        started: float,
        outcome: str,
        error_category: str | None = None,
    ) -> None:
        event_dict: dict[str, Any] = {
            "event": "request_finished",
            "component": "web",
            "operation": "http_request",
            "outcome": outcome,
            "method": request.method,
            "path": request.path,
            "status_code": status,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            "request_id": get_request_id(),
            "correlation_id": get_correlation_id(),
        }
        if error_category is not None:
            event_dict["error_category"] = error_category
        if level == "error":
            _request_logger.error(**event_dict)
        else:
            _request_logger.info(**event_dict)


# Backwards-compatible name from the QA/Foundation logging patch.
CorrelationIdMiddleware = RequestCorrelationMiddleware

__all__ = [
    "CorrelationIdMiddleware",
    "RequestCorrelationMiddleware",
    "TrustedProxyMiddleware",
    "get_trusted_client_ip",
]
