from __future__ import annotations

from functools import lru_cache

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from accounts.identity import LocalIdentityAdapter
from accounts.rate_limit import RateLimitConfig, ValkeyRateLimiter
from accounts.tokens import JwtTokenService, TokenServiceConfig


def token_service_config_from_settings() -> TokenServiceConfig:
    secret = getattr(settings, "JWT_SECRET_KEY", None)
    if not isinstance(secret, str) or len(secret.encode("utf-8")) < 32:
        raise ImproperlyConfigured(
            "JWT_SECRET_KEY must be set to a separate random key of at least 32 bytes "
            "(Foundation settings patch, ADR-0011)."
        )
    issuer = str(getattr(settings, "JWT_ISSUER", "library-system"))
    audience = str(getattr(settings, "JWT_AUDIENCE", "library-api"))
    return TokenServiceConfig(secret_key=secret, issuer=issuer, audience=audience)


def get_token_service() -> JwtTokenService:
    return JwtTokenService(token_service_config_from_settings())


def get_identity_adapter() -> LocalIdentityAdapter:
    return LocalIdentityAdapter()


def rate_limit_config_from_settings() -> RateLimitConfig:
    defaults = RateLimitConfig()
    return RateLimitConfig(
        login_pair_limit=int(
            getattr(settings, "ACCOUNTS_LOGIN_PAIR_LIMIT", defaults.login_pair_limit)
        ),
        login_pair_window_seconds=int(
            getattr(
                settings,
                "ACCOUNTS_LOGIN_PAIR_WINDOW_SECONDS",
                defaults.login_pair_window_seconds,
            )
        ),
        login_ip_limit=int(getattr(settings, "ACCOUNTS_LOGIN_IP_LIMIT", defaults.login_ip_limit)),
        login_ip_window_seconds=int(
            getattr(settings, "ACCOUNTS_LOGIN_IP_WINDOW_SECONDS", defaults.login_ip_window_seconds)
        ),
        login_username_limit=int(
            getattr(settings, "ACCOUNTS_LOGIN_USERNAME_LIMIT", defaults.login_username_limit)
        ),
        login_username_window_seconds=int(
            getattr(
                settings,
                "ACCOUNTS_LOGIN_USERNAME_WINDOW_SECONDS",
                defaults.login_username_window_seconds,
            )
        ),
        registration_ip_limit=int(
            getattr(settings, "ACCOUNTS_REGISTRATION_IP_LIMIT", defaults.registration_ip_limit)
        ),
        registration_ip_window_seconds=int(
            getattr(
                settings,
                "ACCOUNTS_REGISTRATION_IP_WINDOW_SECONDS",
                defaults.registration_ip_window_seconds,
            )
        ),
        recovery_ip_limit=int(
            getattr(settings, "ACCOUNTS_RECOVERY_IP_LIMIT", defaults.recovery_ip_limit)
        ),
        recovery_ip_window_seconds=int(
            getattr(
                settings,
                "ACCOUNTS_RECOVERY_IP_WINDOW_SECONDS",
                defaults.recovery_ip_window_seconds,
            )
        ),
        redis_timeout_seconds=float(
            getattr(settings, "ACCOUNTS_REDIS_TIMEOUT_SECONDS", defaults.redis_timeout_seconds)
        ),
        max_connections=int(
            getattr(settings, "ACCOUNTS_REDIS_MAX_CONNECTIONS", defaults.max_connections)
        ),
    )


@lru_cache(maxsize=8)
def _cached_valkey_limiter(url: str, config: RateLimitConfig) -> ValkeyRateLimiter:
    return ValkeyRateLimiter(url, config)


def get_rate_limiter() -> ValkeyRateLimiter:
    url = str(getattr(settings, "VALKEY_URL", ""))
    if not url:
        raise ImproperlyConfigured("VALKEY_URL must be set for security rate limiting.")
    return _cached_valkey_limiter(url, rate_limit_config_from_settings())
