from __future__ import annotations


class AccountError(Exception):
    """Base error for accounts contracts."""


class AuthenticationFailed(AccountError):
    """Unified identity failure without revealing the reason."""


class TokenError(AccountError):
    """Base error for token service operations."""


class InvalidTokenError(TokenError):
    """Malformed, forged, expired, revoked or otherwise invalid token."""


class RefreshReplayError(InvalidTokenError):
    """A previous-generation refresh token was replayed and its session revoked."""


class InactiveUserError(TokenError):
    """Token operation is not allowed for an inactive user."""


class RateLimiterUnavailable(AccountError):
    """Security rate limiter is unavailable; protected entrypoints fail closed."""
