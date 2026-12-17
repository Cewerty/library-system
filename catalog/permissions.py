from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser

from accounts.models import UserRole
from catalog.contracts import CatalogError

MANAGER_ROLES = frozenset(
    {
        UserRole.Role.LIBRARIAN.value,
        UserRole.Role.ADMIN.value,
    }
)


class CatalogPermissionError(CatalogError):
    """Actor lacks the current librarian/admin role or is inactive."""


def user_can_manage_catalog(user: object) -> bool:
    """Check the current server-side catalog permission for any request user.

    The application role is always read from ``accounts.UserRole`` in the
    database and is never taken from stale attributes, a session cookie or a
    JWT claim. An inactive user or a user without a role is denied.
    """

    if not bool(getattr(user, "is_authenticated", False)):
        return False
    raw_pk = getattr(user, "pk", None)
    if isinstance(raw_pk, bool) or not isinstance(raw_pk, int) or raw_pk <= 0:
        return False
    return bool(
        UserRole.objects.filter(
            user_id=raw_pk,
            role__in=MANAGER_ROLES,
            user__is_active=True,
        ).exists()
    )


def ensure_catalog_manager(actor: AbstractBaseUser) -> None:
    if not user_can_manage_catalog(actor):
        raise CatalogPermissionError("Требуется роль библиотекаря или администратора.")
