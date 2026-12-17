from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import PermissionDenied

from accounts.models import UserRole


def require_operator(actor: AbstractBaseUser) -> None:
    if not UserRole.objects.filter(
        user_id=actor.pk,
        user__is_active=True,
        role__in=(UserRole.Role.LIBRARIAN, UserRole.Role.ADMIN),
    ).exists():
        raise PermissionDenied
