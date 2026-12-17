from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from accounts.errors import AccountError, AuthenticationFailed, InvalidTokenError
from accounts.models import User, UserRole


@dataclass(frozen=True, slots=True)
class TokenPair:
    access_token: str
    refresh_token: str
    access_expires_at: datetime
    refresh_expires_at: datetime
    absolute_expires_at: datetime
    session_id: UUID


class IdentityPort(Protocol):
    """Synchronous username/password authentication port (ADR-0002)."""

    def authenticate(self, *, username: str, password: str) -> User | None: ...


class TokenService(Protocol):
    """Synchronous JWT/session lifecycle port (ADR-0011)."""

    def issue_session(self, user: User) -> TokenPair: ...

    def resolve_access(self, access_token: str) -> User: ...

    def rotate_refresh(self, refresh_token: str) -> TokenPair: ...

    def revoke_session(self, refresh_token: str) -> None: ...


class UserAccessService(Protocol):
    """Application service boundary for explicit role and lifecycle changes.

    Implemented by Accounts/Auth in FEAT-01/FEAT-04; both web views and Django
    Admin call this service instead of writing UserRole/is_staff directly.
    """

    def assign_role(
        self,
        actor: User,
        target_user_id: int,
        role: str,
        *,
        correlation_id: UUID,
    ) -> UserRole: ...

    def deactivate_user(
        self,
        actor: User,
        target_user_id: int,
        *,
        correlation_id: UUID,
    ) -> User: ...

    def reactivate_user(
        self,
        actor: User,
        target_user_id: int,
        *,
        correlation_id: UUID,
    ) -> User: ...


__all__ = [
    "AccountError",
    "AuthenticationFailed",
    "IdentityPort",
    "InvalidTokenError",
    "TokenPair",
    "TokenService",
    "UserAccessService",
]
