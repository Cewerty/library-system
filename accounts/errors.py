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


class RegistrationError(AccountError):
    """Registration input violates the local account policy."""


class UsernameTakenError(RegistrationError):
    """Username is already used in any letter case."""


class PasswordPolicyError(AccountError):
    """New password does not satisfy the shared ADR-0014 policy."""

    def __init__(self, messages: list[str] | tuple[str, ...]) -> None:
        self.messages = tuple(str(message) for message in messages) or (
            "Пароль не соответствует требованиям политики.",
        )
        super().__init__("; ".join(self.messages))


class AccessDeniedError(AccountError):
    """Actor has no server-side permission for this operation."""


class UserNotFoundError(AccountError):
    """Target user does not exist."""


class InvalidRoleError(AccountError):
    """Requested application role is not one of reader/librarian/admin."""


class InvalidRecoveryCodeError(AccountError):
    """Recovery code is malformed, expired, consumed, invalidated or unknown."""


class AccountStateError(AccountError):
    """Operation is not valid for the current account state."""
