from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.contrib.admin import ActionLocation
from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import PermissionDenied
from django.db.models import Model, QuerySet
from django.http import HttpRequest, HttpResponse
from unfold.admin import ModelAdmin as UnfoldModelAdmin  # pyright: ignore[reportMissingTypeStubs]
from unfold.views import ChangeList as UnfoldChangeList  # pyright: ignore[reportMissingTypeStubs]

from accounts.models import User, UserRole
from audit.models import AuditEvent
from audit.queries import audit_event, audit_events

AUDIT_VIEW_ROLES = frozenset(
    {
        UserRole.Role.LIBRARIAN.value,
        UserRole.Role.ADMIN.value,
    }
)


def _current_role(user: AbstractBaseUser) -> str | None:
    raw_pk: object = user.pk
    if not isinstance(raw_pk, int) or isinstance(raw_pk, bool) or raw_pk <= 0:
        return None
    role = (
        UserRole.objects.filter(pk=raw_pk, user__is_active=True)
        .values_list("role", flat=True)
        .first()
    )
    return str(role) if role is not None else None


def _parse_positive_int(raw: str | None) -> tuple[bool, int | None]:
    if raw is None:
        return True, None
    cleaned = raw.strip()
    if not cleaned:
        return True, None
    try:
        parsed = int(cleaned)
    except ValueError:
        return False, None
    if parsed <= 0:
        return False, None
    return True, parsed


_AUDIT_FILTER_PARAMS = ("action", "entity_type", "entity_id", "actor_id")


class AuditEventChangeList(UnfoldChangeList):
    """ChangeList that leaves our explicit read filters to AuditEventAdmin."""

    def get_filters_params(
        self, params: dict[str, list[str]] | None = None
    ) -> dict[str, list[str]]:
        lookup: dict[str, list[str]] = super().get_filters_params(params)
        for name in _AUDIT_FILTER_PARAMS:
            lookup.pop(name, None)
        return lookup


class AuditEventAdmin(UnfoldModelAdmin):
    change_list_template = "admin/audit/auditevent/change_list.html"
    fields = (
        "occurred_at",
        "actor",
        "action",
        "entity_type",
        "entity_id",
        "correlation_id",
        "payload",
    )
    readonly_fields = fields
    list_display = ("occurred_at", "action", "entity_type", "entity_id", "correlation_id")
    list_display_links = ("action",)
    list_per_page = 20
    list_select_related = ("actor",)
    ordering = ("-occurred_at", "-id")
    list_editable: tuple[str, ...] = ()
    actions = None

    def _can_view(self, request: HttpRequest) -> bool:
        user = request.user
        if not isinstance(user, User):
            return False
        if not (user.is_active and user.is_staff):
            return False
        if not user.has_perm("audit.view_auditevent"):
            return False
        return _current_role(user) in AUDIT_VIEW_ROLES

    def _require_view_user(self, request: HttpRequest) -> User:
        if not self._can_view(request):
            raise PermissionDenied
        user = request.user
        if not isinstance(user, User):
            raise PermissionDenied
        return user

    # ---- read-only permissions (even for superuser) --------------------
    def has_module_permission(self, request: HttpRequest) -> bool:
        return self._can_view(request)

    def has_view_permission(self, request: HttpRequest, obj: Model | None = None) -> bool:
        del obj
        return self._can_view(request)

    def has_add_permission(self, request: HttpRequest, obj: Model | None = None) -> bool:
        del request, obj
        return False

    def has_change_permission(self, request: HttpRequest, obj: Model | None = None) -> bool:
        del request, obj
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Model | None = None) -> bool:
        del request, obj
        return False

    def get_actions(
        self,
        request: HttpRequest,
        action_location: ActionLocation = ActionLocation.CHANGE_LIST,
    ) -> dict[str, Any]:
        del request, action_location
        return {}

    # ---- scoped reads ---------------------------------------------------
    def get_changelist(self, request: HttpRequest, **kwargs: Any) -> type[UnfoldChangeList]:
        del request, kwargs
        return AuditEventChangeList

    def get_queryset(self, request: HttpRequest) -> QuerySet[AuditEvent]:
        user = self._require_view_user(request)
        base = audit_events(user)
        action_raw = request.GET.get("action", "")
        entity_type_raw = request.GET.get("entity_type", "")
        action = action_raw.strip() or None
        entity_type = entity_type_raw.strip() or None
        entity_id_ok, entity_id = _parse_positive_int(request.GET.get("entity_id"))
        actor_id_ok, actor_id = _parse_positive_int(request.GET.get("actor_id"))
        if not (entity_id_ok and actor_id_ok):
            return base.none()
        return audit_events(
            user,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            actor_id=actor_id,
        )

    def get_object(
        self, request: HttpRequest, object_id: str, from_field: str | None = None
    ) -> AuditEvent | None:
        del from_field
        user = self._require_view_user(request)
        try:
            event_id = int(object_id)
        except TypeError, ValueError:
            return None
        if event_id <= 0:
            return None
        try:
            return audit_event(user, event_id)
        except AuditEvent.DoesNotExist:
            return None

    # ---- explicit mutation blocks --------------------------------------
    def changelist_view(
        self,
        request: HttpRequest,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        if request.method == "POST":
            raise PermissionDenied("Журнал аудита доступен только для чтения.")
        return super().changelist_view(request, extra_context)

    def save_form(self, request: HttpRequest, form: Any, change: bool) -> Model:
        del request, form, change
        raise PermissionDenied("Журнал аудита доступен только для чтения.")

    def save_model(
        self,
        request: HttpRequest,
        obj: Model,
        form: Any,
        change: bool,
    ) -> None:
        del request, obj, form, change
        raise PermissionDenied("Журнал аудита доступен только для чтения.")

    def save_formset(self, request: HttpRequest, form: Any, formset: Any, change: bool) -> None:
        del request, form, formset, change
        raise PermissionDenied("Журнал аудита доступен только для чтения.")

    def delete_model(self, request: HttpRequest, obj: Model) -> None:
        del request, obj
        raise PermissionDenied("Журнал аудита доступен только для чтения.")

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> None:
        del request, queryset
        raise PermissionDenied("Журнал аудита доступен только для чтения.")

    def get_inline_instances(self, request: HttpRequest, obj: Model | None = None) -> list[Any]:
        del request, obj
        return []


admin.site.register(AuditEvent, AuditEventAdmin)
