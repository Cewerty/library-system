# ruff: noqa: RUF001
from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any, cast

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import (
    BACKEND_SESSION_KEY,
    HASH_SESSION_KEY,
    SESSION_KEY,
)
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)
from django.shortcuts import redirect, render
from django.template.response import TemplateResponse
from django.urls import NoReverseMatch, reverse
from django.utils.cache import add_never_cache_headers
from django.utils.crypto import constant_time_compare
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import csrf_protect
from unfold.sites import UnfoldAdminSite  # pyright: ignore[reportMissingTypeStubs]
from unfold.widgets import BASE_INPUT_CLASSES  # pyright: ignore[reportMissingTypeStubs]

from accounts.access import FORCED_SESSION_MESSAGE, GENERIC_LOGIN_FAILED
from accounts.forms import LoginForm
from accounts.middleware import AUTH_ATTEMPT_CONSUMED_ATTR
from accounts.models import User, UserRole
from accounts.runtime import get_identity_adapter

ADMIN_SESSION_COOKIE_NAME = "__Secure-library_admin_session"
ADMIN_SESSION_COOKIE_PATH = "/admin/"
ADMIN_SESSION_AGE_SECONDS = 8 * 60 * 60
ADMIN_AUTH_VERSION_SESSION_KEY = "library_admin_auth_version"
ADMIN_STAFF_ROLES = frozenset(
    {
        UserRole.Role.LIBRARIAN.value,
        UserRole.Role.ADMIN.value,
    }
)
_STAFF_AUTH_BACKEND = "django.contrib.auth.backends.ModelBackend"


def role_for_user_id(user_id: int) -> str | None:
    role = UserRole.objects.filter(pk=user_id).values_list("role", flat=True).first()
    if role is None:
        return None
    return str(role)


def _session_user_id(session: Any) -> int | None:
    raw = session.get(SESSION_KEY)
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    if isinstance(raw, str) and raw.isdigit():
        value = int(raw)
        return value if value > 0 else None
    return None


def resolve_admin_staff_user(request: HttpRequest) -> User | None:
    """Verify the database-backed staff session and current RBAC state.

    Every protected request must pass the standard Django session auth hash,
    the stored auth_version accepted at login, active is_active/is_staff and
    the current application role from PostgreSQL. Django model permissions
    are checked separately by each admin operation that requires them.
    """

    session = getattr(request, "session", None)
    if session is None:
        return None
    user_id = _session_user_id(session)
    if user_id is None:
        return None
    stored_hash = session.get(HASH_SESSION_KEY)
    if not isinstance(stored_hash, str) or not stored_hash:
        return None
    stored_version = session.get(ADMIN_AUTH_VERSION_SESSION_KEY)
    if isinstance(stored_version, bool) or not isinstance(stored_version, int):
        return None
    backend_path = session.get(BACKEND_SESSION_KEY)
    if not isinstance(backend_path, str) or backend_path not in settings.AUTHENTICATION_BACKENDS:
        return None
    fresh = User.objects.filter(pk=user_id).first()
    if fresh is None or not fresh.is_active or not fresh.is_staff:
        return None
    if not constant_time_compare(stored_hash, fresh.get_session_auth_hash()):
        return None
    if stored_version != fresh.auth_version:
        return None
    current_user = getattr(request, "user", None)
    if not bool(getattr(current_user, "is_authenticated", False)):
        return None
    current_pk = getattr(current_user, "pk", None)
    if isinstance(current_pk, bool) or not isinstance(current_pk, int):
        return None
    if current_pk != int(fresh.pk):
        return None
    role = role_for_user_id(int(fresh.pk))
    if role is None or role not in ADMIN_STAFF_ROLES:
        return None
    return fresh


class StaffLoginForm(LoginForm):
    """LoginForm styled with Unfold input classes for /admin/login/."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        input_classes = " ".join(BASE_INPUT_CLASSES)
        self.fields["username"].widget.attrs["class"] = input_classes
        self.fields["password"].widget.attrs["class"] = input_classes


class ProtectedAdminSite(UnfoldAdminSite):  # pyright: ignore[reportMissingTypeStubs]
    """Unfold AdminSite with isolated staff session and strict auth contour.

    Wire via ``accounts.admin_config.ProtectedAdminConfig`` as the
    ``django.contrib.admin`` AppConfig and use ``unfold.apps.BasicAppConfig``
    so Django resolves ``admin.site`` to this class.
    """

    admin_session_age = ADMIN_SESSION_AGE_SECONDS
    login_template = "accounts/staff/admin_login.html"
    site_title = "Библиотечная система клуба «Среда» — управление"
    site_header = "Библиотечная система клуба «Среда»"
    index_title = "Панель управления"

    def __init__(self, name: str = "admin") -> None:
        super().__init__(name)
        self.install_protected_defaults()

    def install_protected_defaults(self) -> None:
        """Remove global destructive action (idempotent for test setups)."""

        for attr_name in ("_actions", "_global_actions"):
            mapping = getattr(self, attr_name, None)
            if isinstance(mapping, dict):
                cast(dict[str, Any], mapping).pop("delete_selected", None)

    def has_permission(self, request: HttpRequest) -> bool:
        return resolve_admin_staff_user(request) is not None

    def admin_view(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        view: Callable[..., HttpResponse],
        cacheable: bool = False,
    ) -> Callable[..., HttpResponse]:
        @wraps(view)
        def inner(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            logout_path = reverse("admin:logout", current_app=self.name)
            is_logout = request.path == logout_path
            staff_user = resolve_admin_staff_user(request)
            if staff_user is None:
                if is_logout and request.method == "POST":
                    return view(request, *args, **kwargs)
                self._clear_invalid_admin_session(request)
                return redirect_to_login(
                    request.get_full_path(),
                    reverse("admin:login", current_app=self.name),
                )
            cast(Any, request).admin_staff_user = staff_user
            request.session.set_expiry(self.admin_session_age)
            response = view(request, *args, **kwargs)
            if not cacheable and response.get("Cache-Control") != "no-store":
                add_never_cache_headers(response)
            return response

        wrapped: Callable[..., HttpResponse] = inner
        if not getattr(view, "csrf_exempt", False):
            wrapped = csrf_protect(wrapped)
        return wrapped

    def _clear_invalid_admin_session(self, request: HttpRequest) -> None:
        session = getattr(request, "session", None)
        if session is None:
            return
        had_auth = any(
            key in session
            for key in (SESSION_KEY, HASH_SESSION_KEY, ADMIN_AUTH_VERSION_SESSION_KEY)
        )
        if had_auth:
            session.flush()
            messages.info(request, FORCED_SESSION_MESSAGE)

    def _safe_next(self, request: HttpRequest, candidate: str | None) -> str | None:
        if not candidate:
            return None
        if url_has_allowed_host_and_scheme(
            candidate,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            return candidate
        return None

    def _authenticate_and_login_staff(
        self,
        request: HttpRequest,
        *,
        username: str,
        password: str,
    ) -> bool:
        candidate = get_identity_adapter().authenticate(username=username, password=password)
        if candidate is None or candidate.pk is None:
            return False
        with transaction.atomic():
            locked = User.objects.select_for_update().filter(pk=candidate.pk).first()
            if locked is None or not locked.is_active or not locked.is_staff:
                return False
            if locked.auth_version != candidate.auth_version:
                return False
            if not constant_time_compare(locked.password, candidate.password):
                return False
            role = role_for_user_id(int(locked.pk))
            if role is None or role not in ADMIN_STAFF_ROLES:
                return False
            auth_login(request, locked, backend=_STAFF_AUTH_BACKEND)
            request.session[ADMIN_AUTH_VERSION_SESSION_KEY] = locked.auth_version
            request.session.set_expiry(self.admin_session_age)
            return True

    def login(
        self,
        request: HttpRequest,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        if request.method not in ("GET", "POST"):
            return HttpResponseNotAllowed(["GET", "POST"])
        raw_next = request.POST.get("next") if request.method == "POST" else request.GET.get("next")
        next_url = self._safe_next(request, raw_next)
        redirect_url = next_url or reverse("admin:index", current_app=self.name)

        if request.method == "GET" and self.has_permission(request):
            response = HttpResponseRedirect(redirect_url)
            add_never_cache_headers(response)
            return response

        if request.method == "POST":
            if getattr(request, AUTH_ATTEMPT_CONSUMED_ATTR, None) != "login":
                response = render(request, "accounts/service_unavailable.html", status=503)
                response["Cache-Control"] = "no-store"
                return response
            form = StaffLoginForm(request.POST)
            if form.is_valid():
                if self._authenticate_and_login_staff(
                    request,
                    username=str(form.cleaned_data["username"]),
                    password=str(form.cleaned_data["password"]),
                ):
                    response = redirect(redirect_url)
                    response["Cache-Control"] = "no-store"
                    return response
                form.add_error(None, GENERIC_LOGIN_FAILED)
        else:
            form = StaffLoginForm(initial={"next": next_url or ""})

        context: dict[str, Any] = {
            **self.each_context(request),
            "title": "Вход в панель управления",
            "subtitle": None,
            "app_path": request.get_full_path(),
            "username": "",
            "form": form,
            "next": next_url or "",
        }
        if extra_context:
            context.update(extra_context)
        response = TemplateResponse(
            request,
            self.login_template or "accounts/staff/admin_login.html",
            context,
        )
        add_never_cache_headers(response)
        return response

    def logout(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        request: HttpRequest,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        del extra_context
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        target = self._safe_next(request, request.POST.get("next")) or reverse(
            "admin:login", current_app=self.name
        )
        auth_logout(request)
        response = HttpResponseRedirect(target)
        response["Cache-Control"] = "no-store"
        return response

    def password_change(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        request: HttpRequest,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        del request, extra_context
        raise PermissionDenied("Direct password change is disabled in Admin.")

    def password_change_done(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        request: HttpRequest,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        del request, extra_context
        raise PermissionDenied("Direct password change is disabled in Admin.")

    def _sidebar_item(
        self,
        request: HttpRequest,
        *,
        title: str,
        url_name: str,
        icon: str,
        has_permission: bool = True,
        prefix_match: bool = False,
        extra_active_match: Callable[[str, str], bool] | None = None,
    ) -> dict[str, Any] | None:
        if not has_permission:
            return None
        try:
            link = reverse(url_name, current_app=self.name)
        except NoReverseMatch:
            return None
        if extra_active_match is not None:
            active = extra_active_match(request.path, link)
        elif prefix_match:
            active = request.path.startswith(link)
        else:
            active = request.path == link
        return {
            "title": title,
            "link": link,
            "icon": icon,
            "has_permission": True,
            "active": active,
        }

    def _sidebar_group(
        self,
        title: str,
        candidates: list[dict[str, Any] | None],
        *,
        separator: bool = False,
    ) -> dict[str, Any] | None:
        items = [item for item in candidates if item is not None]
        if not items:
            return None
        return {
            "title": title,
            "separator": separator,
            "collapsible": False,
            "items": items,
        }

    def get_sidebar_list(self, request: HttpRequest) -> list[dict[str, Any]]:
        groups: list[dict[str, Any]] = list(super().get_sidebar_list(request))
        staff_user = resolve_admin_staff_user(request)
        if staff_user is None:
            return groups
        role = role_for_user_id(int(staff_user.pk))
        if role not in ADMIN_STAFF_ROLES:
            return groups

        def _is_loan_list_or_change(path: str, base_link: str) -> bool:
            return path == base_link or (path.startswith(base_link) and path.endswith("/change/"))

        planned_groups = [
            self._sidebar_group(
                "Выдача и возврат",
                [
                    self._sidebar_item(
                        request,
                        title="Выдача займа",
                        url_name="admin:circulation_loan_issue",
                        icon="outbound",
                        has_permission=staff_user.has_perm("circulation.add_loan"),
                    ),
                    self._sidebar_item(
                        request,
                        title="Активные займы",
                        url_name="admin:circulation_loan_active",
                        icon="menu_book",
                        has_permission=staff_user.has_perm("circulation.view_loan"),
                    ),
                    self._sidebar_item(
                        request,
                        title="Просроченные займы",
                        url_name="admin:circulation_loan_overdue",
                        icon="warning",
                        has_permission=staff_user.has_perm("circulation.view_loan"),
                    ),
                    self._sidebar_item(
                        request,
                        title="Поиск читателя",
                        url_name="admin:circulation_loan_reader_lookup",
                        icon="person_search",
                        has_permission=staff_user.has_perm("circulation.view_loan"),
                    ),
                    self._sidebar_item(
                        request,
                        title="Все займы",
                        url_name="admin:circulation_loan_changelist",
                        icon="list_alt",
                        has_permission=staff_user.has_perm("circulation.view_loan"),
                        extra_active_match=_is_loan_list_or_change,
                    ),
                ],
            ),
            self._sidebar_group(
                "Каталог",
                [
                    self._sidebar_item(
                        request,
                        title="Книги",
                        url_name="admin:catalog_book_changelist",
                        icon="book",
                        has_permission=staff_user.has_perm("catalog.view_book"),
                        prefix_match=True,
                    ),
                    self._sidebar_item(
                        request,
                        title="Экземпляры",
                        url_name="admin:catalog_bookcopy_changelist",
                        icon="inventory_2",
                        has_permission=staff_user.has_perm("catalog.view_bookcopy"),
                        prefix_match=True,
                    ),
                    self._sidebar_item(
                        request,
                        title="Авторы",
                        url_name="admin:catalog_author_changelist",
                        icon="group",
                        has_permission=staff_user.has_perm("catalog.view_author"),
                        prefix_match=True,
                    ),
                    self._sidebar_item(
                        request,
                        title="Категории",
                        url_name="admin:catalog_category_changelist",
                        icon="category",
                        has_permission=staff_user.has_perm("catalog.view_category"),
                        prefix_match=True,
                    ),
                ],
                separator=True,
            ),
            self._sidebar_group(
                "Аккаунты",
                [
                    self._sidebar_item(
                        request,
                        title="Код восстановления",
                        url_name="admin:accounts_user_recovery_code",
                        icon="key",
                        has_permission=True,
                    ),
                    self._sidebar_item(
                        request,
                        title="Пользователи",
                        url_name="admin:accounts_user_changelist",
                        icon="manage_accounts",
                        has_permission=staff_user.has_perm("accounts.view_user"),
                        prefix_match=True,
                    ),
                    self._sidebar_item(
                        request,
                        title="Роли пользователей",
                        url_name="admin:accounts_userrole_changelist",
                        icon="admin_panel_settings",
                        has_permission=staff_user.has_perm("accounts.view_userrole"),
                        prefix_match=True,
                    ),
                    self._sidebar_item(
                        request,
                        title="Коды восстановления",
                        url_name="admin:accounts_recoverycode_changelist",
                        icon="pin",
                        has_permission=staff_user.has_perm("accounts.view_recoverycode"),
                        prefix_match=True,
                    ),
                    self._sidebar_item(
                        request,
                        title="Refresh-сессии",
                        url_name="admin:accounts_refreshsession_changelist",
                        icon="devices",
                        has_permission=staff_user.has_perm("accounts.view_refreshsession"),
                        prefix_match=True,
                    ),
                ],
                separator=True,
            ),
            self._sidebar_group(
                "Аудит",
                [
                    self._sidebar_item(
                        request,
                        title="Журнал аудита",
                        url_name="admin:audit_auditevent_changelist",
                        icon="history",
                        has_permission=staff_user.has_perm("audit.view_auditevent"),
                        prefix_match=True,
                    ),
                ],
                separator=True,
            ),
        ]
        groups.extend(group for group in planned_groups if group is not None)
        return groups


__all__ = [
    "ADMIN_AUTH_VERSION_SESSION_KEY",
    "ADMIN_SESSION_AGE_SECONDS",
    "ADMIN_SESSION_COOKIE_NAME",
    "ADMIN_SESSION_COOKIE_PATH",
    "ADMIN_STAFF_ROLES",
    "ProtectedAdminSite",
    "resolve_admin_staff_user",
    "role_for_user_id",
]
