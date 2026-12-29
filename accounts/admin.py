from __future__ import annotations

from typing import Any, cast

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.utils import unquote
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db.models import QuerySet
from django.db.models.functions import Lower
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
)
from django.shortcuts import redirect, render
from django.urls import URLPattern, path, reverse
from django.utils import timezone
from unfold.admin import ModelAdmin  # pyright: ignore[reportMissingTypeStubs]
from unfold.widgets import BASE_INPUT_CLASSES  # pyright: ignore[reportMissingTypeStubs]

from accounts.admin_site import (
    ADMIN_STAFF_ROLES,
    resolve_admin_staff_user,
    role_for_user_id,
)
from accounts.errors import AccessDeniedError, InvalidRoleError, UserNotFoundError
from accounts.models import RecoveryCode, RefreshSession, User, UserRole
from accounts.normalization import normalize_username
from accounts.services import DjangoUserAccessService, issue_recovery_code
from config.logging import current_correlation_id

ADMIN_ONLY_ROLE = UserRole.Role.ADMIN.value


class RecoveryCodeIssueForm(forms.Form):
    username = forms.CharField(
        label="Имя пользователя (username)",
        max_length=150,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "off",
                "autocapitalize": "none",
                "spellcheck": "false",
                "class": " ".join(BASE_INPUT_CLASSES),
            }
        ),
        error_messages={"required": "Введите имя пользователя."},
    )


def _require_site_staff(request: HttpRequest) -> User:
    user = resolve_admin_staff_user(request)
    if user is None:
        raise PermissionDenied
    return user


def _require_admin_role(request: HttpRequest) -> User:
    user = _require_site_staff(request)
    if role_for_user_id(int(user.pk)) != ADMIN_ONLY_ROLE:
        raise PermissionDenied
    return user


def _require_admin_permission(request: HttpRequest, permission: str) -> User:
    user = _require_admin_role(request)
    if not user.has_perm(permission):
        raise PermissionDenied
    return user


def _parse_object_id(object_id: str) -> int:
    raw = unquote(str(object_id))
    try:
        value = int(raw)
    except ValueError:
        raise Http404("Object not found.") from None
    if value <= 0:
        raise Http404("Object not found.")
    return value


def _get_user_or_404(object_id: str) -> User:
    pk = _parse_object_id(object_id)
    target = User.objects.filter(pk=pk).first()
    if target is None:
        raise Http404("User not found.")
    return target


def _role_label(role: str | None) -> str:
    if role is None:
        return "—"
    return str(dict(UserRole.Role.choices).get(role, role))


def _active_loans_warning(actor: User, user_id: int) -> list[Any]:
    # Local import keeps the dependency inverted: accounts must not import
    # catalog/circulation; web composition combines the public circulation query.
    from web.staff_accounts import active_loans_for_user

    return list(active_loans_for_user(actor, user_id))


class _AdminOnlyModelAdmin(ModelAdmin):  # pyright: ignore[reportMissingTypeStubs]
    """Accounts admin base: admin-only role, read-only, no delete/actions."""

    actions = None

    def _staff_user(self, request: HttpRequest) -> User | None:
        return resolve_admin_staff_user(request)

    def _is_admin_actor(self, request: HttpRequest) -> bool:
        user = self._staff_user(request)
        if user is None:
            return False
        return role_for_user_id(int(user.pk)) == ADMIN_ONLY_ROLE

    def has_module_permission(self, request: HttpRequest) -> bool:
        if not self._is_admin_actor(request):
            return False
        user = self._staff_user(request)
        opts = cast(Any, self).opts
        return user is not None and bool(user.has_module_perms(str(opts.app_label)))

    def has_view_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        del obj
        if not self._is_admin_actor(request):
            return False
        user = self._staff_user(request)
        if user is None:
            return False
        opts = cast(Any, self).opts
        return bool(
            user.has_perm(f"{opts.app_label}.view_{opts.model_name}")
            or user.has_perm(f"{opts.app_label}.change_{opts.model_name}")
        )

    def has_add_permission(self, request: HttpRequest) -> bool:
        del request
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        del request, obj
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        del request, obj
        return False

    def get_actions(self, request: HttpRequest, action_location: Any = None) -> dict[str, Any]:
        del request, action_location
        return {}

    def changeform_view(
        self,
        request: HttpRequest,
        object_id: str | None = None,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        if request.method == "POST":
            raise PermissionDenied("Direct editing is disabled in Admin.")
        return super().changeform_view(request, object_id, form_url, extra_context)

    def save_model(
        self,
        request: HttpRequest,
        obj: Any,
        form: Any,
        change: bool,
    ) -> None:
        del request, obj, form, change
        raise PermissionDenied("Direct editing is disabled in Admin.")

    def save_related(
        self,
        request: HttpRequest,
        form: Any,
        formsets: Any,
        change: bool,
    ) -> None:
        del request, form, formsets, change
        raise PermissionDenied("Direct editing is disabled in Admin.")


@admin.register(User)
class StaffUserAdmin(_AdminOnlyModelAdmin):
    """Admin-only user view with service-backed role/lifecycle/recovery actions.

    Direct add/change/delete of User, password hash and infrastructure fields
    (is_staff/groups/user_permissions) is disabled. Role changes and
    deactivation/reactivation go through DjangoUserAccessService; recovery
    codes go through issue_recovery_code. Librarians cannot list or edit users
    here; they only reach the dedicated recovery-code issuance view.
    """

    list_display = (
        "username",
        "full_name_display",
        "role_display",
        "is_active",
        "is_staff",
    )
    list_filter = ("is_active", "is_staff")
    search_fields = ("username", "first_name", "last_name", "faculty", "group")
    ordering = ("username",)
    list_per_page = 50
    fieldsets = (
        (
            "Профиль",
            {
                "fields": (
                    "username",
                    "last_name",
                    "first_name",
                    "patronymic",
                    "faculty",
                    "group",
                )
            },
        ),
        (
            "Статус и роль",
            {
                "fields": (
                    "role_display",
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "auth_version",
                    "last_login",
                    "date_joined",
                )
            },
        ),
    )
    readonly_fields = (
        "username",
        "last_name",
        "first_name",
        "patronymic",
        "faculty",
        "group",
        "role_display",
        "is_active",
        "is_staff",
        "is_superuser",
        "auth_version",
        "last_login",
        "date_joined",
    )
    exclude = ("password", "groups", "user_permissions")
    change_form_template = "accounts/staff/admin_user_change.html"

    @admin.display(description="ФИО")
    def full_name_display(self, obj: User) -> str:
        parts = [str(obj.last_name), str(obj.first_name)]
        if obj.patronymic:
            parts.append(str(obj.patronymic))
        return " ".join(part for part in parts if part).strip() or str(obj.username)

    @admin.display(description="Прикладная роль")
    def role_display(self, obj: User) -> str:
        return _role_label(role_for_user_id(int(obj.pk)))

    def render_change_form(
        self,
        request: HttpRequest,
        context: dict[str, Any],
        add: bool = False,
        change: bool = False,
        form_url: str = "",
        obj: User | None = None,
    ) -> HttpResponse:
        staff_user = resolve_admin_staff_user(request)
        role = role_for_user_id(int(staff_user.pk)) if staff_user is not None else None
        can_manage_roles = bool(
            staff_user is not None
            and role == ADMIN_ONLY_ROLE
            and staff_user.has_perm("accounts.change_userrole")
        )
        can_manage_lifecycle = bool(
            staff_user is not None
            and role == ADMIN_ONLY_ROLE
            and staff_user.has_perm("accounts.change_user")
        )
        context.update(
            {
                "account_role_choices": UserRole.Role.choices,
                "account_current_role": (
                    role_for_user_id(int(obj.pk)) if obj is not None else None
                ),
                "account_can_manage_roles": can_manage_roles,
                "account_can_manage_lifecycle": can_manage_lifecycle,
            }
        )
        return cast(
            HttpResponse,
            cast(Any, super()).render_change_form(
                request,
                context,
                add=add,
                change=change,
                form_url=form_url,
                obj=obj,
            ),
        )

    def get_urls(self) -> list[URLPattern]:
        admin_view = self.admin_site.admin_view
        custom_urls: list[URLPattern] = [
            path(
                "recovery-code/",
                admin_view(self.recovery_code_view),
                name="accounts_user_recovery_code",
            ),
            path(
                "<path:object_id>/password/",
                admin_view(self.password_change_denied),
                name="accounts_user_password_change",
            ),
            path(
                "<path:object_id>/assign-role/",
                admin_view(self.assign_role_view),
                name="accounts_user_assign_role",
            ),
            path(
                "<path:object_id>/deactivate/",
                admin_view(self.deactivate_view),
                name="accounts_user_deactivate",
            ),
            path(
                "<path:object_id>/reactivate/",
                admin_view(self.reactivate_view),
                name="accounts_user_reactivate",
            ),
        ]
        return [*custom_urls, *super().get_urls()]

    def password_change_denied(self, request: HttpRequest, object_id: str) -> HttpResponse:
        del request, object_id
        raise PermissionDenied("Direct password change is disabled in Admin.")

    def recovery_code_view(self, request: HttpRequest) -> HttpResponse:
        staff_user = _require_site_staff(request)
        role = role_for_user_id(int(staff_user.pk))
        if role is None or role not in ADMIN_STAFF_ROLES:
            raise PermissionDenied("Recovery codes are issued by staff only.")

        if request.method == "POST":
            form = RecoveryCodeIssueForm(request.POST)
            if form.is_valid():
                username = normalize_username(str(form.cleaned_data["username"]))
                target = (
                    User.objects.annotate(_ci_username=Lower("username"))
                    .filter(_ci_username=username)
                    .first()
                )
                if target is None:
                    form.add_error("username", "Пользователь не найден.")
                else:
                    try:
                        issued = issue_recovery_code(
                            staff_user,
                            int(target.pk),
                            correlation_id=current_correlation_id(),
                        )
                    except AccessDeniedError:
                        form.add_error(
                            "username",
                            "Недостаточно прав для выдачи кода этому пользователю.",
                        )
                    except UserNotFoundError:
                        form.add_error("username", "Пользователь не найден.")
                    else:
                        response = render(
                            request,
                            "accounts/staff/admin_recovery_result.html",
                            {
                                **self.admin_site.each_context(request),
                                "title": "Код восстановления выдан",
                                "opts": cast(Any, self).opts,
                                "target_user": target,
                                "issued_code": issued.code,
                                "expires_at": issued.expires_at,
                                "can_view_target_user": role == ADMIN_ONLY_ROLE,
                            },
                        )
                        response["Cache-Control"] = "no-store"
                        return response
        elif request.method == "GET":
            initial: dict[str, str] = {}
            prefill = request.GET.get("username")
            if prefill:
                initial["username"] = prefill.strip()
            form = RecoveryCodeIssueForm(initial=initial)
        else:
            return HttpResponseNotAllowed(["GET", "POST"])

        response = render(
            request,
            "accounts/staff/admin_recovery_form.html",
            {
                **self.admin_site.each_context(request),
                "title": "Выдача кода восстановления",
                "opts": cast(Any, self).opts,
                "form": form,
                "staff_role": role,
            },
        )
        response["Cache-Control"] = "no-store"
        return response

    def assign_role_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        actor = _require_admin_permission(request, "accounts.change_userrole")
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        target = _get_user_or_404(object_id)
        new_role = str(request.POST.get("role", ""))
        target_url = reverse("admin:accounts_user_change", args=[int(target.pk)])
        if new_role not in UserRole.Role.values:
            messages.error(request, "Недопустимая роль.")
            return redirect(target_url)
        try:
            DjangoUserAccessService().assign_role(
                actor,
                int(target.pk),
                new_role,
                correlation_id=current_correlation_id(),
            )
        except AccessDeniedError as exc:
            raise PermissionDenied from exc
        except InvalidRoleError:
            messages.error(request, "Недопустимая роль.")
        except UserNotFoundError as exc:
            raise Http404("User not found.") from exc
        else:
            messages.success(request, "Роль обновлена.")
        return redirect(target_url)

    def deactivate_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        actor = _require_admin_permission(request, "accounts.change_user")
        if request.method not in ("GET", "POST"):
            return HttpResponseNotAllowed(["GET", "POST"])
        target = _get_user_or_404(object_id)
        active_loans = _active_loans_warning(actor, int(target.pk))
        form_error = ""
        if request.method == "POST":
            if not request.POST.get("confirm"):
                form_error = "Подтвердите деактивацию пользователя."
            else:
                try:
                    DjangoUserAccessService().deactivate_user(
                        actor,
                        int(target.pk),
                        correlation_id=current_correlation_id(),
                    )
                except AccessDeniedError as exc:
                    raise PermissionDenied from exc
                except UserNotFoundError as exc:
                    raise Http404("User not found.") from exc
                else:
                    messages.success(request, "Пользователь деактивирован.")
                    return redirect(reverse("admin:accounts_user_change", args=[int(target.pk)]))
        response = render(
            request,
            "accounts/staff/admin_user_deactivate.html",
            {
                **self.admin_site.each_context(request),
                "title": "Подтверждение деактивации",
                "opts": cast(Any, self).opts,
                "target": target,
                "target_role_label": _role_label(role_for_user_id(int(target.pk))),
                "active_loans": active_loans,
                "active_loan_count": len(active_loans),
                "form_error": form_error,
                "now": timezone.now(),
            },
        )
        response["Cache-Control"] = "no-store"
        return response

    def reactivate_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        actor = _require_admin_permission(request, "accounts.change_user")
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        target = _get_user_or_404(object_id)
        try:
            DjangoUserAccessService().reactivate_user(
                actor,
                int(target.pk),
                correlation_id=current_correlation_id(),
            )
        except AccessDeniedError as exc:
            raise PermissionDenied from exc
        except UserNotFoundError as exc:
            raise Http404("User not found.") from exc
        else:
            messages.success(request, "Пользователь реактивирован.")
        return redirect(reverse("admin:accounts_user_change", args=[int(target.pk)]))


@admin.register(UserRole)
class StaffUserRoleAdmin(_AdminOnlyModelAdmin):
    list_display = ("user", "role")
    list_select_related = ("user",)
    search_fields = ("user__username",)
    ordering = ("user__username",)
    fields = ("user", "role")
    readonly_fields = ("user", "role")


@admin.register(RefreshSession)
class StaffRefreshSessionAdmin(_AdminOnlyModelAdmin):
    list_display = (
        "user",
        "generation",
        "revoked_reason",
        "created_at",
        "refresh_expires_at",
        "absolute_expires_at",
        "revoked_at",
    )
    list_select_related = ("user",)
    search_fields = ("user__username",)
    ordering = ("-created_at", "-id")
    fields = (
        "id",
        "user",
        "generation",
        "created_at",
        "refresh_expires_at",
        "absolute_expires_at",
        "revoked_at",
        "revoked_reason",
    )
    readonly_fields = fields

    def get_queryset(self, request: HttpRequest) -> QuerySet[RefreshSession]:
        qs = cast(QuerySet[RefreshSession], cast(Any, super()).get_queryset(request))
        return qs.select_related("user")


@admin.register(RecoveryCode)
class StaffRecoveryCodeAdmin(_AdminOnlyModelAdmin):
    list_display = (
        "user",
        "issued_by",
        "created_at",
        "expires_at",
        "consumed_at",
        "invalidated_at",
    )
    list_select_related = ("user", "issued_by")
    search_fields = ("user__username", "issued_by__username")
    ordering = ("-created_at", "-id")
    exclude = ("code_hash",)
    fields = (
        "user",
        "issued_by",
        "created_at",
        "expires_at",
        "consumed_at",
        "invalidated_at",
    )
    readonly_fields = fields

    def get_queryset(self, request: HttpRequest) -> QuerySet[RecoveryCode]:
        qs = cast(QuerySet[RecoveryCode], cast(Any, super()).get_queryset(request))
        return qs.select_related("user", "issued_by")


# Group membership and group permissions are synchronized from UserRole and
# must not be editable directly through Django Admin (ADR-0018).
if admin.site.is_registered(Group):
    admin.site.unregister(Group)

# Hard delete / delete_selected is forbidden for all roles including superuser.
for _attr_name in ("_actions", "_global_actions"):
    _mapping = getattr(admin.site, _attr_name, None)
    if isinstance(_mapping, dict):
        cast(dict[str, Any], _mapping).pop("delete_selected", None)


__all__ = [
    "StaffRecoveryCodeAdmin",
    "StaffRefreshSessionAdmin",
    "StaffUserAdmin",
    "StaffUserRoleAdmin",
]
