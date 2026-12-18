from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import structlog
from django.http import HttpRequest, HttpResponse

from config.logging import (
    get_correlation_id,
    reset_correlation_id,
    set_correlation_id,
)

_request_logger = structlog.get_logger("library.request")


def _valid_correlation_header(raw: str) -> str | None:
    candidate = raw.strip()
    if not candidate:
        return None
    try:
        return str(UUID(candidate))
    except ValueError:
        return None


class CorrelationIdMiddleware:
    """Bind a per-request correlation ID and emit one sanitized JSON access log.

    Only method, path (without query string) and status are logged so tokens,
    recovery codes, cookies, query secrets and request bodies never reach logs.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        incoming = _valid_correlation_header(str(request.META.get("HTTP_X_CORRELATION_ID", "")))
        correlation_id = incoming or str(uuid4())
        token = set_correlation_id(correlation_id)
        request_any: Any = request
        request_any.correlation_id = correlation_id
        started = time.perf_counter()
        try:
            try:
                response = self.get_response(request)
            except Exception:
                self._emit(
                    level="error",
                    request=request,
                    status=500,
                    started=started,
                    outcome="unhandled_exception",
                )
                raise
            self._emit(
                level="info" if response.status_code < 500 else "error",
                request=request,
                status=response.status_code,
                started=started,
                outcome="ok" if response.status_code < 500 else "server_error",
            )
            response["X-Correlation-ID"] = correlation_id
            return response
        finally:
            reset_correlation_id(token)

    def _emit(
        self,
        *,
        level: str,
        request: HttpRequest,
        status: int,
        started: float,
        outcome: str,
    ) -> None:
        event_dict: dict[str, Any] = {
            "event": "http.request.completed",
            "method": request.method,
            "path": request.path,
            "status": status,
            "outcome": outcome,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            "correlation_id": get_correlation_id(),
        }
        if level == "error":
            _request_logger.error(**event_dict)
        else:
            _request_logger.info(**event_dict)


__all__ = ["CorrelationIdMiddleware"]
