from __future__ import annotations

import time
from datetime import timedelta
from uuid import uuid4

import pytest
from redis import Redis

from accounts.errors import RateLimiterUnavailable
from accounts.rate_limit import (
    FakeRateLimiter,
    RateLimitConfig,
    ValkeyRateLimiter,
)
from accounts.tokens import TokenServiceConfig
from config.env import get_settings


@pytest.mark.unit
def test_rate_limit_config_validation() -> None:
    with pytest.raises(ValueError):
        RateLimitConfig(login_pair_limit=0)
    with pytest.raises(ValueError):
        RateLimitConfig(redis_timeout_seconds=0)
    with pytest.raises(ValueError):
        TokenServiceConfig(secret_key="x" * 32, access_ttl=timedelta(0))


@pytest.mark.unit
def test_fake_rate_limiter_login_limits_retry_after_and_all_scopes_increment() -> None:
    now = [1000.0]
    config = RateLimitConfig(
        login_pair_limit=2,
        login_pair_window_seconds=10,
        login_ip_limit=3,
        login_ip_window_seconds=10,
        login_username_limit=2,
        login_username_window_seconds=10,
    )
    limiter = FakeRateLimiter(config, clock=lambda: now[0])

    assert limiter.hit_login(ip="10.0.0.1", username=" Alice ").allowed is True
    assert limiter.hit_login(ip="10.0.0.1", username="alice").allowed is True

    denied = limiter.hit_login(ip="10.0.0.1", username="ALICE")
    assert denied.allowed is False
    assert denied.retry_after_seconds == 10

    # A denied attempt still consumes every related bucket: IP bucket is now
    # over its limit 3 even for another username.
    denied_other = limiter.hit_login(ip="10.0.0.1", username="bob")
    assert denied_other.allowed is False
    assert denied_other.retry_after_seconds == 10

    # Username bucket is shared across different IPs.
    other_ip_denied = limiter.hit_login(ip="10.0.0.2", username="alice")
    assert other_ip_denied.allowed is False

    # Fixed window is not extended by denied attempts; after 4 more seconds
    # remaining TTL is 6 seconds (ceil), then access is restored at expiry.
    now[0] = 1004.0
    remaining = limiter.hit_login(ip="10.0.0.1", username="alice")
    assert remaining.allowed is False
    assert remaining.retry_after_seconds == 6
    now[0] = 1010.0
    assert limiter.hit_login(ip="10.0.0.1", username="alice").allowed is True
    assert limiter.hit_login(ip="10.0.0.2", username="alice").allowed is True


@pytest.mark.unit
def test_fake_rate_limiter_username_independent_of_ip_and_registration() -> None:
    now = [2000.0]
    config = RateLimitConfig(
        login_pair_limit=5,
        login_pair_window_seconds=60,
        login_ip_limit=20,
        login_ip_window_seconds=60,
        login_username_limit=2,
        login_username_window_seconds=60,
        registration_ip_limit=2,
        registration_ip_window_seconds=3600,
    )
    limiter = FakeRateLimiter(config, clock=lambda: now[0])

    assert limiter.hit_login(ip="10.0.0.1", username="Alice").allowed
    assert limiter.hit_login(ip="10.0.0.2", username=" alice ").allowed
    third = limiter.hit_login(ip="10.0.0.3", username="ALICE")
    assert third.allowed is False
    assert third.retry_after_seconds == 60

    assert limiter.hit_registration(ip="10.0.0.9").allowed
    assert limiter.hit_registration(ip="10.0.0.9").allowed
    reg_denied = limiter.hit_registration(ip="10.0.0.9")
    assert reg_denied.allowed is False
    assert reg_denied.retry_after_seconds == 3600

    now[0] += 3600.0
    assert limiter.hit_registration(ip="10.0.0.9").allowed is True

    with pytest.raises(RateLimiterUnavailable):
        limiter.hit_login(ip="  ", username="alice")
    with pytest.raises(RateLimiterUnavailable):
        limiter.hit_login(ip="10.0.0.1", username="   ")
    with pytest.raises(RateLimiterUnavailable):
        limiter.hit_registration(ip="")


@pytest.mark.integration
def test_real_valkey_adapter_language_atomicity_and_fail_closed() -> None:
    settings = get_settings()
    config = RateLimitConfig(
        login_pair_limit=2,
        login_pair_window_seconds=3,
        login_ip_limit=2,
        login_ip_window_seconds=3,
        login_username_limit=2,
        login_username_window_seconds=3,
        registration_ip_limit=2,
        registration_ip_window_seconds=3,
        redis_timeout_seconds=1.0,
    )
    limiter = ValkeyRateLimiter(settings.valkey_url, config)
    suffix = uuid4().hex
    ip = f"203.0.113.{int(suffix[:2], 16) % 250 + 1}"
    username = f"rate_user_{suffix}"
    raw_client = Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
        settings.valkey_url, protocol=2, decode_responses=False
    )

    try:
        assert (
            limiter._client.connection_pool.connection_kwargs.get("protocol") == 2  # pyright: ignore[reportPrivateUsage]
        )
        assert limiter.hit_login(ip=ip, username=f"  {username}  ").allowed is True
        assert limiter.hit_login(ip=ip, username=username.upper()).allowed is True
        denied = limiter.hit_login(ip=ip, username=username)
        assert denied.allowed is False
        assert denied.retry_after_seconds is not None
        assert 1 <= denied.retry_after_seconds <= 3

        normalized = username.lower()
        pair_key = f"rate:login:pair:{ip}:{normalized}"
        ip_key = f"rate:login:ip:{ip}"
        username_key = f"rate:login:username:{normalized}"
        pair_count = int(raw_client.get(pair_key) or 0)
        ip_count = int(raw_client.get(ip_key) or 0)
        username_count = int(raw_client.get(username_key) or 0)
        assert pair_count > config.login_pair_limit
        assert ip_count > config.login_ip_limit
        assert username_count > config.login_username_limit

        for _ in range(2):
            assert limiter.hit_registration(ip=ip).allowed is True
        registration_denied = limiter.hit_registration(ip=ip)
        assert registration_denied.allowed is False
        assert registration_denied.retry_after_seconds == 3
    finally:
        raw_client.delete(
            f"rate:login:pair:{ip}:{username.lower()}",
            f"rate:login:ip:{ip}",
            f"rate:login:username:{username.lower()}",
            f"rate:registration:ip:{ip}",
        )
        raw_client.close()
        limiter.close()

    broken = ValkeyRateLimiter(
        "redis://127.0.0.1:1/0",
        RateLimitConfig(redis_timeout_seconds=0.2, max_connections=2),
    )
    started = time.monotonic()
    try:
        with pytest.raises(RateLimiterUnavailable):
            broken.hit_login(ip="127.0.0.1", username="alice")
    finally:
        broken.close()
    assert time.monotonic() - started < 2.0
