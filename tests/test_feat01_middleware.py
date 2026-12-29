from __future__ import annotations

from typing import Any

import pytest
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory

from accounts.errors import RateLimiterUnavailable
from accounts.middleware import AuthAttemptRateLimitMiddleware, get_trusted_client_ip
from accounts.rate_limit import FakeRateLimiter, RateLimitConfig
from tests.feat01.helpers import configure_auth_settings, extract_csrf

pytestmark = pytest.mark.unit


class _UnavailableLimiter:
    def hit_login(self, *, ip: str, username: str) -> Any:
        del ip, username
        raise RateLimiterUnavailable("down")

    def hit_registration(self, *, ip: str) -> Any:
        del ip
        raise RateLimiterUnavailable("down")


def _middleware(get_response: Any) -> AuthAttemptRateLimitMiddleware:
    return AuthAttemptRateLimitMiddleware(get_response)


def _post(path: str, data: dict[str, str], *, remote: str = "198.51.100.7") -> HttpRequest:
    request = RequestFactory().post(path, data)
    request.META["REMOTE_ADDR"] = remote
    return request


def test_trusted_client_ip_direct_and_trusted_proxy_contract(settings: Any) -> None:
    settings.ACCOUNTS_TRUSTED_PROXY_IPS = []
    request = _post("/auth/login/", {"username": "alice"}, remote="198.51.100.7")
    request.META["HTTP_X_FORWARDED_FOR"] = "203.0.113.99"
    assert get_trusted_client_ip(request) == "198.51.100.7"

    settings.ACCOUNTS_TRUSTED_PROXY_IPS = ["10.0.0.2"]
    proxy_request = _post("/auth/login/", {"username": "alice"}, remote="10.0.0.2")
    proxy_request.META["HTTP_X_FORWARDED_FOR"] = "203.0.113.5"
    assert get_trusted_client_ip(proxy_request) == "203.0.113.5"

    proxy_request.META["HTTP_X_FORWARDED_FOR"] = "203.0.113.5, 10.0.0.1"
    assert get_trusted_client_ip(proxy_request) is None
    proxy_request.META["HTTP_X_FORWARDED_FOR"] = ""
    assert get_trusted_client_ip(proxy_request) is None
    proxy_request.META["HTTP_X_FORWARDED_FOR"] = "not-an-ip"
    assert get_trusted_client_ip(proxy_request) is None

    unknown_remote = _post("/auth/login/", {"username": "alice"}, remote="")
    assert get_trusted_client_ip(unknown_remote) is None


def test_login_post_consumes_all_scopes_and_429_sets_retry_after(
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    settings.ACCOUNTS_TRUSTED_PROXY_IPS = []
    limiter = FakeRateLimiter(
        RateLimitConfig(
            login_pair_limit=2,
            login_pair_window_seconds=60,
            login_ip_limit=10,
            login_ip_window_seconds=60,
            login_username_limit=10,
            login_username_window_seconds=60,
        )
    )
    monkeypatch.setattr("accounts.middleware.get_rate_limiter", lambda: limiter)
    calls: list[HttpRequest] = []

    def get_response(request: HttpRequest) -> HttpResponse:
        calls.append(request)
        return HttpResponse("view")

    mw = _middleware(get_response)
    assert mw(_post("/auth/login/", {"username": " Alice ", "password": "x"})).status_code == 200
    assert mw(_post("/auth/login/", {"username": "alice", "password": "x"})).status_code == 200
    limited = mw(_post("/auth/login/", {"username": "ALICE", "password": "x"}))
    assert limited.status_code == 429
    assert limited["Retry-After"] == "60"
    assert len(calls) == 2


def test_registration_post_and_blank_username_bucket(
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    settings.ACCOUNTS_TRUSTED_PROXY_IPS = []
    limiter = FakeRateLimiter(
        RateLimitConfig(
            registration_ip_limit=1,
            registration_ip_window_seconds=3600,
            login_pair_limit=1,
            login_pair_window_seconds=60,
            login_ip_limit=1,
            login_ip_window_seconds=60,
            login_username_limit=1,
            login_username_window_seconds=60,
        )
    )
    monkeypatch.setattr("accounts.middleware.get_rate_limiter", lambda: limiter)

    def get_response(request: HttpRequest) -> HttpResponse:
        del request
        return HttpResponse("view")

    mw = _middleware(get_response)

    assert mw(_post("/auth/register/", {"username": "x"})).status_code == 200
    denied = mw(_post("/auth/register/", {"username": "y"}))
    assert denied.status_code == 429
    assert int(denied["Retry-After"]) == 3600

    # Blank username still spends the IP and pair/username sentinel scopes.
    assert mw(_post("/auth/login/", {"username": "", "password": "x"})).status_code == 200
    second = mw(_post("/auth/login/", {"username": "   ", "password": "x"}))
    assert second.status_code == 429


def test_limiter_unavailable_or_untrusted_ip_returns_503_before_view(
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    settings.ACCOUNTS_TRUSTED_PROXY_IPS = []
    monkeypatch.setattr("accounts.middleware.get_rate_limiter", lambda: _UnavailableLimiter())
    calls: list[HttpRequest] = []

    def get_response(request: HttpRequest) -> HttpResponse:
        calls.append(request)
        return HttpResponse("view")

    mw = _middleware(get_response)
    response = mw(_post("/auth/login/", {"username": "alice", "password": "secret-value"}))
    assert response.status_code == 503
    html = response.content.decode()
    assert "Сервис временно недоступен. Попробуйте ещё раз." in html
    assert "secret-value" not in html
    assert calls == []

    registration = mw(_post("/auth/register/", {"username": "alice"}))
    assert registration.status_code == 503
    assert calls == []

    settings.ACCOUNTS_TRUSTED_PROXY_IPS = ["10.0.0.2"]
    mw_ok = _middleware(get_response)
    untrusted = _post("/auth/login/", {"username": "alice"}, remote="10.0.0.2")
    untrusted.META["HTTP_X_FORWARDED_FOR"] = "1.2.3.4, 5.6.7.8"
    assert mw_ok(untrusted).status_code == 503
    assert calls == []


def test_invalid_csrf_still_consumes_exactly_one_attempt_before_csrf(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    limiter = FakeRateLimiter(
        RateLimitConfig(
            login_pair_limit=1,
            login_pair_window_seconds=60,
            login_ip_limit=10,
            login_ip_window_seconds=60,
            login_username_limit=10,
            login_username_window_seconds=60,
            registration_ip_limit=1,
            registration_ip_window_seconds=60,
        )
    )
    configure_auth_settings(settings, monkeypatch, tmp_path, limiter=limiter)
    client = Client(enforce_csrf_checks=True)

    # GET issues CSRF cookie/form, but POST omits the token -> CSRF 403.
    login_page = client.get("/auth/login/", secure=True)
    assert login_page.status_code == 200
    token = extract_csrf(login_page.content.decode())
    assert token
    response = client.post(
        "/auth/login/",
        {"username": "alice", "password": "x"},
        secure=True,
    )
    assert response.status_code == 403
    limited = client.post(
        "/auth/login/",
        {"username": "alice", "password": "x"},
        secure=True,
    )
    assert limited.status_code == 429
    assert limited["Retry-After"] == "60"

    monkeypatch.setattr("accounts.views._directory_suggestions", lambda: ((), (), ()))
    register_page = client.get("/auth/register/", secure=True)
    assert register_page.status_code == 200
    first_register = client.post("/auth/register/", {"username": "bob"}, secure=True)
    assert first_register.status_code == 403
    second_register = client.post("/auth/register/", {"username": "bob"}, secure=True)
    assert second_register.status_code == 429
    assert second_register["Retry-After"] == "60"
