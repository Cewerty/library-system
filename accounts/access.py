# ruff: noqa: RUF001
from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any, Concatenate, ParamSpec, cast

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import NoReverseMatch, reverse

from accounts.cookies import ACCESS_COOKIE_NAME
from accounts.errors import InvalidTokenError
from accounts.models import User, UserRole
from accounts.runtime import get_identity_adapter, get_token_service

GENERIC_LOGIN_FAILED = "Не удалось войти. Проверьте имя пользователя и пароль."
FORCED_SESSION_MESSAGE = "Сессия завершена. Войдите снова."
LOGIN_REQUIRED_MESSAGE = "Войдите, чтобы открыть личный кабинет."
LOGOUT_MESSAGE = "Вы вышли из аккаунта."
REGISTERED_MESSAGE = "Аккаунт создан. Теперь войдите."
RECOVERY_COMPLETED_MESSAGE = "Пароль изменён. Войдите с новым паролем."

P = ParamSpec("P")


def get_user_role(user: User) -> str | None:
    """Return the current application role from PostgreSQL on every call."""

    if user.pk is None:
        return None
    row = UserRole.objects.filter(pk=user.pk).first()
    if row is None:
        return None
    return str(row.role)


def has_role(user: User, *allowed_roles: str) -> bool:
    if not user.is_active:
        return False
    role = get_user_role(user)
    return role is not None and role in allowed_roles


def login_url() -> str:
    try:
        return reverse("web:accounts:login")
    except NoReverseMatch:
        return "/auth/login/"


def landing_url_for_user(user: User) -> str:
    role = get_user_role(user)
    if role is None or role == UserRole.Role.READER.value:
        return "/account/"
    return "/admin/"


def resolve_request_jwt(request: HttpRequest) -> tuple[User | None, str]:
    """Resolve only the JWT access cookie; Django/staff sessions are ignored.

    Returns (user, state) where state is "authenticated", "anonymous" (no
    access cookie) or "invalid" (present but forged/expired/revoked/inactive).
    """

    token = request.COOKIES.get(ACCESS_COOKIE_NAME)
    if not token:
        return None, "anonymous"
    try:
        user = get_token_service().resolve_access(token)
    except InvalidTokenError:
        return None, "invalid"
    return user, "authenticated"


def get_request_jwt_user(request: HttpRequest) -> User | None:
    cached = getattr(request, "jwt_user", None)
    if isinstance(cached, User):
        return cached
    return resolve_request_jwt(request)[0]


def jwt_login_required[**P](
    view_func: Callable[Concatenate[HttpRequest, P], HttpResponse],
) -> Callable[Concatenate[HttpRequest, P], HttpResponse]:
    """Protect ordinary routes with JWT-only authentication (ADR-0002/0011)."""

    @wraps(view_func)
    def wrapped(request: HttpRequest, *args: P.args, **kwargs: P.kwargs) -> HttpResponse:
        user, state = resolve_request_jwt(request)
        if user is None:
            if state == "invalid":
                messages.info(request, FORCED_SESSION_MESSAGE)
            else:
                messages.info(request, LOGIN_REQUIRED_MESSAGE)
            return redirect(login_url())
        request_any = cast(Any, request)
        request_any.jwt_user = user
        request_any.jwt_role = get_user_role(user)
        return view_func(request, *args, **kwargs)

    return wrapped


def jwt_role_required(
    *allowed_roles: str,
) -> Callable[
    [Callable[Concatenate[HttpRequest, P], HttpResponse]],
    Callable[Concatenate[HttpRequest, P], HttpResponse],
]:
    """Reusable server-side role check for FEAT-04 and other future screens."""

    def decorator(
        view_func: Callable[Concatenate[HttpRequest, P], HttpResponse],
    ) -> Callable[Concatenate[HttpRequest, P], HttpResponse]:
        @wraps(view_func)
        def wrapped(request: HttpRequest, *args: P.args, **kwargs: P.kwargs) -> HttpResponse:
            user, state = resolve_request_jwt(request)
            if user is None:
                if state == "invalid":
                    messages.info(request, FORCED_SESSION_MESSAGE)
                else:
                    messages.info(request, LOGIN_REQUIRED_MESSAGE)
                return redirect(login_url())
            role = get_user_role(user)
            if role is None or role not in allowed_roles:
                raise PermissionDenied
            request_any = cast(Any, request)
            request_any.jwt_user = user
            request_any.jwt_role = role
            return view_func(request, *args, **kwargs)

        return wrapped

    return decorator


__all__ = [
    "FORCED_SESSION_MESSAGE",
    "GENERIC_LOGIN_FAILED",
    "LOGIN_REQUIRED_MESSAGE",
    "LOGOUT_MESSAGE",
    "RECOVERY_COMPLETED_MESSAGE",
    "REGISTERED_MESSAGE",
    "get_identity_adapter",
    "get_request_jwt_user",
    "get_token_service",
    "get_user_role",
    "has_role",
    "jwt_login_required",
    "jwt_role_required",
    "landing_url_for_user",
    "login_url",
    "resolve_request_jwt",
]
