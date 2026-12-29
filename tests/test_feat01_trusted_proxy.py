from __future__ import annotations

from typing import Any

import pytest
from django.http import HttpRequest
from django.test import RequestFactory

from accounts.middleware import AuthAttemptRateLimitMiddleware, get_trusted_client_ip

pytestmark = pytest.mark.unit


def test_trusted_proxy_mode_rejects_untrusted_peer_even_without_forwarded_header(
    settings: Any,
) -> None:
    settings.ACCOUNTS_TRUSTED_PROXY_IPS = ["10.0.0.2"]
    request: HttpRequest = RequestFactory().post("/auth/login/", {"username": "alice"})
    request.META["REMOTE_ADDR"] = "198.51.100.7"
    request.META["HTTP_X_FORWARDED_FOR"] = "203.0.113.5"
    assert get_trusted_client_ip(request) is None

    request.META.pop("HTTP_X_FORWARDED_FOR")
    assert get_trusted_client_ip(request) is None


def test_middleware_returns_503_for_untrusted_peer_when_proxy_required(
    settings: Any,
) -> None:
    settings.ACCOUNTS_TRUSTED_PROXY_IPS = ["10.0.0.2"]
    called = False

    def get_response(request: HttpRequest) -> Any:
        nonlocal called
        del request
        called = True
        raise AssertionError("view must not be called without trusted client IP")

    request: HttpRequest = RequestFactory().post("/auth/login/", {"username": "alice"})
    request.META["REMOTE_ADDR"] = "198.51.100.7"
    response = AuthAttemptRateLimitMiddleware(get_response)(request)
    assert response.status_code == 503
    assert called is False
