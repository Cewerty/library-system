from __future__ import annotations

import ipaddress
from collections.abc import Callable, Collection, Sequence
from typing import Any, cast

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render

from accounts.errors import RateLimiterUnavailable
from accounts.rate_limit import RateLimitDecision
from accounts.runtime import get_rate_limiter

LOGIN_PATHS = frozenset({"/auth/login/", "/admin/login/"})
REGISTRATION_PATHS = frozenset({"/auth/register/"})
RECOVERY_PATHS = frozenset({"/auth/recovery/"})
EMPTY_USERNAME_BUCKET = "\x00"
AUTH_ATTEMPT_CONSUMED_ATTR = "auth_attempt_consumed"


def _parse_ip(value: str) -> str | None:
    candidate = value.strip()
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def _trusted_proxy_ips() -> set[str]:
    raw: object = getattr(settings, "ACCOUNTS_TRUSTED_PROXY_IPS", [])
    if isinstance(raw, str):
        items: Sequence[object] = [item.strip() for item in raw.split(",") if item.strip()]
    elif isinstance(raw, Collection):
        items = [str(item) for item in cast(Collection[object], raw)]
    else:
        items = []
    result: set[str] = set()
    for item in items:
        parsed = _parse_ip(str(item))
        if parsed:
            result.add(parsed)
    return result


def get_trusted_client_ip(request: HttpRequest) -> str | None:
    """Resolve the client IP per ADR-0006/0010 trusted Caddy contract.

    - Direct connection (no trusted proxies configured): REMOTE_ADDR only;
      incoming X-Forwarded-For is ignored.
    - With trusted proxies configured: the remote peer must be a trusted proxy
      and X-Forwarded-For must contain exactly one valid address. Multiple,
      missing or malformed values are not trustworthy -> None -> 503.
    - Production runs ``config.middleware.TrustedProxyMiddleware`` before the
      auth middleware; when it has processed the request, its validated result
      (including an explicit fail-closed None) is authoritative.
    """

    if "trusted_client_ip" in request.__dict__:
        value = request.__dict__.get("trusted_client_ip")
        return value if isinstance(value, str) else None
    remote = _parse_ip(str(request.META.get("REMOTE_ADDR", "")))
    if remote is None:
        return None
    trusted = _trusted_proxy_ips()
    if not trusted:
        return remote
    if remote not in trusted:
        # Production trusts client addresses only from the configured Caddy
        # peer. Any other peer cannot establish a trustworthy client IP.
        return None
    forwarded = str(request.META.get("HTTP_X_FORWARDED_FOR", ""))
    if not forwarded.strip() or "," in forwarded:
        return None
    return _parse_ip(forwarded)


def _apply_decision(request: HttpRequest, decision: RateLimitDecision) -> HttpResponse | None:
    if decision.allowed:
        return None
    retry_after = max(1, int(decision.retry_after_seconds or 1))
    response = render(
        request,
        "accounts/rate_limited.html",
        {"retry_after_seconds": retry_after},
        status=429,
    )
    response["Retry-After"] = str(retry_after)
    return response


SERVICE_UNAVAILABLE_INLINE = "Сервис временно недоступен. Попробуйте ещё раз."
_INLINE_UNAVAILABLE_PARTIALS: dict[str, tuple[str, str]] = {
    "/auth/login/": ("accounts/partials/_login_form.html", "LoginForm"),
    "/auth/register/": ("accounts/partials/_register_form.html", "RegistrationForm"),
    "/auth/recovery/": ("accounts/partials/_recovery_form.html", "RecoveryForm"),
}


def _is_htmx_request(request: HttpRequest) -> bool:
    return str(request.META.get("HTTP_HX_REQUEST", "")).strip().lower() == "true"


def _inline_unavailable_partial(request: HttpRequest) -> HttpResponse | None:
    mapping = _INLINE_UNAVAILABLE_PARTIALS.get(request.path)
    if mapping is None:
        return None
    template_name, form_name = mapping
    # Local import keeps settings import order free of models during startup.
    from accounts import forms as account_forms

    form_classes: dict[str, type[Any]] = {
        "LoginForm": account_forms.LoginForm,
        "RegistrationForm": account_forms.RegistrationForm,
        "RecoveryForm": account_forms.RecoveryForm,
    }
    form_class = form_classes[form_name]
    response = render(
        request,
        template_name,
        {
            "form": form_class(),
            "next": "",
            "inline_service_error": SERVICE_UNAVAILABLE_INLINE,
        },
        status=503,
    )
    response["Cache-Control"] = "no-store"
    return response


def _unavailable(request: HttpRequest) -> HttpResponse:
    if _is_htmx_request(request):
        partial = _inline_unavailable_partial(request)
        if partial is not None:
            return partial
    response = render(request, "accounts/service_unavailable.html", status=503)
    response["Cache-Control"] = "no-store"
    return response


class AuthAttemptRateLimitMiddleware:
    """Consume every login/registration POST attempt before CSRF and Argon2id.

    Must be placed before django.middleware.csrf.CsrfViewMiddleware so a POST
    with an invalid CSRF token still spends exactly one attempt (AC-AUTH-02/04).
    If Valkey is down or the trusted IP is unknown, returns 503 before CSRF,
    credentials check, User creation or token issuance (fail-closed).
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self._get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if request.method == "POST":
            path = request.path
            if path in LOGIN_PATHS:
                return self._handle_attempt(request, kind="login")
            if path in REGISTRATION_PATHS:
                return self._handle_attempt(request, kind="registration")
            if path in RECOVERY_PATHS:
                return self._handle_attempt(request, kind="recovery")
        return self._get_response(request)

    def _handle_attempt(self, request: HttpRequest, *, kind: str) -> HttpResponse:
        ip = get_trusted_client_ip(request)
        if ip is None:
            return _unavailable(request)
        limiter = get_rate_limiter()
        try:
            if kind == "login":
                username_raw = str(request.POST.get("username", ""))
                bucket_username = username_raw if username_raw.strip() else EMPTY_USERNAME_BUCKET
                decision = limiter.hit_login(ip=ip, username=bucket_username)
            elif kind == "recovery":
                decision = limiter.hit_recovery(ip=ip)
            else:
                decision = limiter.hit_registration(ip=ip)
        except RateLimiterUnavailable:
            return _unavailable(request)
        limited = _apply_decision(request, decision)
        if limited is not None:
            return limited
        request_any = cast(Any, request)
        setattr(request_any, AUTH_ATTEMPT_CONSUMED_ATTR, kind)
        return self._get_response(request)


__all__ = [
    "AUTH_ATTEMPT_CONSUMED_ATTR",
    "LOGIN_PATHS",
    "RECOVERY_PATHS",
    "REGISTRATION_PATHS",
    "AuthAttemptRateLimitMiddleware",
    "get_trusted_client_ip",
]
