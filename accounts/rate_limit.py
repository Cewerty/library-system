from __future__ import annotations

import contextlib
import math
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast

from redis import Redis
from redis.exceptions import RedisError

from accounts.errors import RateLimiterUnavailable
from accounts.normalization import normalize_username


@dataclass(frozen=True, slots=True)
class RateLimitConfig:
    login_pair_limit: int = 5
    login_pair_window_seconds: int = 15 * 60
    login_ip_limit: int = 20
    login_ip_window_seconds: int = 15 * 60
    login_username_limit: int = 15
    login_username_window_seconds: int = 15 * 60
    registration_ip_limit: int = 3
    registration_ip_window_seconds: int = 60 * 60
    recovery_ip_limit: int = 5
    recovery_ip_window_seconds: int = 15 * 60
    redis_timeout_seconds: float = 2.0
    max_connections: int = 32

    def __post_init__(self) -> None:
        positive_ints = (
            self.login_pair_limit,
            self.login_pair_window_seconds,
            self.login_ip_limit,
            self.login_ip_window_seconds,
            self.login_username_limit,
            self.login_username_window_seconds,
            self.registration_ip_limit,
            self.registration_ip_window_seconds,
            self.recovery_ip_limit,
            self.recovery_ip_window_seconds,
            self.max_connections,
        )
        if any(value < 1 for value in positive_ints):
            raise ValueError("all rate-limit limits, windows and pool size must be positive")
        if self.redis_timeout_seconds <= 0:
            raise ValueError("redis_timeout_seconds must be positive")


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    retry_after_seconds: int | None = None


class RateLimiter(Protocol):
    def hit_login(self, *, ip: str, username: str) -> RateLimitDecision: ...

    def hit_registration(self, *, ip: str) -> RateLimitDecision: ...

    def hit_recovery(self, *, ip: str) -> RateLimitDecision: ...


_LUA_CHECK_AND_INCREMENT = """
local count = #KEYS
local denied = false
local max_ttl_ms = 0
for i = 1, count do
  local limit = tonumber(ARGV[i])
  local window = tonumber(ARGV[count + i])
  local current = redis.call('INCR', KEYS[i])
  if current == 1 then
    redis.call('EXPIRE', KEYS[i], window)
  end
  local pttl = redis.call('PTTL', KEYS[i])
  if pttl < 0 then
    redis.call('EXPIRE', KEYS[i], window)
    pttl = window * 1000
  end
  if current > limit then
    denied = true
    if pttl > max_ttl_ms then
      max_ttl_ms = pttl
    end
  end
end
if denied then
  local retry_after = math.floor((max_ttl_ms + 999) / 1000)
  if retry_after < 1 then
    retry_after = 1
  end
  return {0, retry_after}
end
return {1, 0}
"""


def _require_ip(ip: str) -> str:
    value = ip.strip()
    if not value:
        raise RateLimiterUnavailable("trusted client IP is required")
    return value


def _parse_decision(raw: object) -> RateLimitDecision:
    if not isinstance(raw, (list, tuple)):
        raise RateLimiterUnavailable("unexpected rate limiter response")
    raw_sequence = cast(Sequence[object], raw)
    if len(raw_sequence) < 2:
        raise RateLimiterUnavailable("unexpected rate limiter response")
    sequence = list(raw_sequence)
    try:
        allowed_code = int(cast(int, sequence[0]))
        retry_after = int(cast(int, sequence[1]))
    except (TypeError, ValueError) as exc:
        raise RateLimiterUnavailable("malformed rate limiter response") from exc
    if allowed_code == 1:
        return RateLimitDecision(allowed=True)
    if allowed_code == 0:
        return RateLimitDecision(allowed=False, retry_after_seconds=max(1, retry_after))
    raise RateLimiterUnavailable("unexpected rate limiter decision")


class ValkeyRateLimiter:
    """Synchronous redis-py RESP2 adapter with atomic parameterized Lua."""

    def __init__(
        self,
        url: str,
        config: RateLimitConfig | None = None,
        *,
        client: Redis | None = None,
    ) -> None:
        self._config = config or RateLimitConfig()
        self._owns_client = client is None
        if client is None:
            self._client = Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
                url,
                protocol=2,
                socket_connect_timeout=self._config.redis_timeout_seconds,
                socket_timeout=self._config.redis_timeout_seconds,
                max_connections=self._config.max_connections,
                decode_responses=False,
            )
        else:
            self._client = client

    def close(self) -> None:
        if self._owns_client:
            with contextlib.suppress(Exception):
                self._client.close()

    def _run(self, keys: list[str], limits: list[int], windows: list[int]) -> RateLimitDecision:
        args: list[str] = [str(value) for value in limits] + [str(value) for value in windows]
        try:
            raw: Any = self._client.eval(  # type: ignore[reportUnknownMemberType]
                _LUA_CHECK_AND_INCREMENT,
                len(keys),
                *keys,
                *args,
            )
        except (RedisError, OSError, TimeoutError) as exc:
            raise RateLimiterUnavailable("security rate limiter is unavailable") from exc
        return _parse_decision(raw)

    def hit_login(self, *, ip: str, username: str) -> RateLimitDecision:
        client_ip = _require_ip(ip)
        normalized_username = normalize_username(username)
        if not normalized_username:
            raise RateLimiterUnavailable("normalized username is required")
        keys = [
            f"rate:login:pair:{client_ip}:{normalized_username}",
            f"rate:login:ip:{client_ip}",
            f"rate:login:username:{normalized_username}",
        ]
        limits = [
            self._config.login_pair_limit,
            self._config.login_ip_limit,
            self._config.login_username_limit,
        ]
        windows = [
            self._config.login_pair_window_seconds,
            self._config.login_ip_window_seconds,
            self._config.login_username_window_seconds,
        ]
        return self._run(keys, limits, windows)

    def hit_registration(self, *, ip: str) -> RateLimitDecision:
        client_ip = _require_ip(ip)
        return self._run(
            [f"rate:registration:ip:{client_ip}"],
            [self._config.registration_ip_limit],
            [self._config.registration_ip_window_seconds],
        )

    def hit_recovery(self, *, ip: str) -> RateLimitDecision:
        client_ip = _require_ip(ip)
        return self._run(
            [f"rate:recovery:ip:{client_ip}"],
            [self._config.recovery_ip_limit],
            [self._config.recovery_ip_window_seconds],
        )


class FakeRateLimiter:
    """Deterministic in-memory RateLimiter for unit tests only."""

    def __init__(
        self,
        config: RateLimitConfig | None = None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._config = config or RateLimitConfig()
        self._clock = clock or time.monotonic
        self._counters: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()

    def _run(self, keys: list[str], limits: list[int], windows: list[int]) -> RateLimitDecision:
        now = float(self._clock())
        with self._lock:
            denied = False
            max_ttl_seconds = 0.0
            for key, limit, window in zip(keys, limits, windows, strict=True):
                existing = self._counters.get(key)
                if existing is None or existing[1] <= now:
                    count = 1
                    expires_at = now + window
                else:
                    count = existing[0] + 1
                    expires_at = existing[1]
                self._counters[key] = (count, expires_at)
                if count > limit:
                    denied = True
                    remaining = max(0.0, expires_at - now)
                    max_ttl_seconds = max(max_ttl_seconds, remaining)
            if denied:
                return RateLimitDecision(
                    allowed=False,
                    retry_after_seconds=max(1, math.ceil(max_ttl_seconds)),
                )
            return RateLimitDecision(allowed=True)

    def hit_login(self, *, ip: str, username: str) -> RateLimitDecision:
        client_ip = _require_ip(ip)
        normalized_username = normalize_username(username)
        if not normalized_username:
            raise RateLimiterUnavailable("normalized username is required")
        return self._run(
            [
                f"rate:login:pair:{client_ip}:{normalized_username}",
                f"rate:login:ip:{client_ip}",
                f"rate:login:username:{normalized_username}",
            ],
            [
                self._config.login_pair_limit,
                self._config.login_ip_limit,
                self._config.login_username_limit,
            ],
            [
                self._config.login_pair_window_seconds,
                self._config.login_ip_window_seconds,
                self._config.login_username_window_seconds,
            ],
        )

    def hit_registration(self, *, ip: str) -> RateLimitDecision:
        client_ip = _require_ip(ip)
        return self._run(
            [f"rate:registration:ip:{client_ip}"],
            [self._config.registration_ip_limit],
            [self._config.registration_ip_window_seconds],
        )

    def hit_recovery(self, *, ip: str) -> RateLimitDecision:
        client_ip = _require_ip(ip)
        return self._run(
            [f"rate:recovery:ip:{client_ip}"],
            [self._config.recovery_ip_limit],
            [self._config.recovery_ip_window_seconds],
        )
