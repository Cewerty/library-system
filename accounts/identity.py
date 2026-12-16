from __future__ import annotations

from collections.abc import Mapping

from django.db.models.functions import Lower

from accounts.models import User
from accounts.normalization import normalize_username


class LocalIdentityAdapter:
    """Local Django credentials adapter; returns an active User or None."""

    def authenticate(self, *, username: str, password: str) -> User | None:
        normalized = normalize_username(username)
        if not normalized or not password:
            return None
        user = (
            User.objects.annotate(_ci_username=Lower("username"))
            .filter(_ci_username=normalized)
            .first()
        )
        if user is None:
            return None
        if not user.is_active:
            return None
        if not user.check_password(password):
            return None
        return user


class FakeIdentityAdapter:
    """Deterministic in-memory IdentityPort implementation for unit tests."""

    def __init__(self, users: Mapping[str, tuple[str, User]] | None = None) -> None:
        self._users: dict[str, tuple[str, User]] = {}
        if users is not None:
            for raw_username, entry in users.items():
                self._users[normalize_username(raw_username)] = entry

    def authenticate(self, *, username: str, password: str) -> User | None:
        entry = self._users.get(normalize_username(username))
        if entry is None:
            return None
        expected_password, user = entry
        if expected_password != password:
            return None
        if not user.is_active:
            return None
        return user
