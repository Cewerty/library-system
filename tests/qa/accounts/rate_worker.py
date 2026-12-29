from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, cast


def multiprocess_rate_worker(
    barrier: Any,
    results: Any,
    valkey_url: str,
    ip: str,
    username: str,
    limit: int,
) -> None:
    """Independent spawned process sharing only the real Valkey quota store."""

    project_root = Path(__file__).resolve().parents[3]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")

    import django

    django.setup()

    from django.conf import settings
    from django.http import HttpRequest, HttpResponse
    from django.test import RequestFactory

    import accounts.middleware as middleware_module
    from accounts.rate_limit import RateLimitConfig, ValkeyRateLimiter

    settings.ACCOUNTS_TRUSTED_PROXY_IPS = []
    config = RateLimitConfig(
        login_pair_limit=limit,
        login_pair_window_seconds=900,
        login_ip_limit=1000,
        login_ip_window_seconds=900,
        login_username_limit=1000,
        login_username_window_seconds=900,
        registration_ip_limit=1000,
        registration_ip_window_seconds=3600,
        recovery_ip_limit=1000,
        recovery_ip_window_seconds=900,
        redis_timeout_seconds=2.0,
        max_connections=8,
    )
    limiter = ValkeyRateLimiter(valkey_url, config)
    cast(Any, middleware_module).get_rate_limiter = lambda: limiter

    def get_response(request: HttpRequest) -> HttpResponse:
        del request
        return HttpResponse("ok", status=200)

    middleware = middleware_module.AuthAttemptRateLimitMiddleware(get_response)
    factory = RequestFactory()
    statuses: list[int] = []
    try:
        barrier.wait(timeout=15.0)
        for _ in range(4):
            request = factory.post("/auth/login/", {"username": username, "password": "x"})
            request.META["REMOTE_ADDR"] = ip
            response = middleware(request)
            statuses.append(int(response.status_code))
        results.put(statuses)
    finally:
        limiter.close()
