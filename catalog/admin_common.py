from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

from django.contrib import messages
from django.contrib.admin import ActionLocation
from django.contrib.admin.utils import unquote
from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import PermissionDenied
from django.db.models import Model, QuerySet
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)
from django.urls import URLPattern, path, reverse
from django.views.decorators.csrf import csrf_protect
from unfold.admin import ModelAdmin as UnfoldModelAdmin  # pyright: ignore[reportMissingTypeStubs]

from catalog.contracts import (
    CatalogError,
    CatalogValidationError,
)
from catalog.permissions import CatalogPermissionError, user_can_manage_catalog
from web.staff_catalog import StaffCatalogError

_SERVICE_ERROR_ATTR = "_catalog_admin_service_form_errors"


class _ServiceFormRejected(Exception):
    """Internal signal: the service refused the save; re-render form errors."""


def model_pk(obj: Model) -> int:
    raw_pk: object = obj.pk
    if isinstance(raw_pk, int) and not isinstance(raw_pk, bool):
        return raw_pk
    raise Http404("Запись не найдена.")


def staff_actor(request: HttpRequest) -> AbstractBaseUser:
    return cast(AbstractBaseUser, request.user)


def _catalog_error_messages(exc: CatalogError) -> dict[str | None, list[str]]:
    if isinstance(exc, CatalogValidationError) and exc.args:
        raw = exc.args[0]
        if isinstance(raw, dict):
            collected: dict[str | None, list[str]] = {}
            for key, value in cast(dict[object, object], raw).items():
                field_name = str(key) if isinstance(key, str) else None
                if isinstance(value, (list, tuple)):
                    messages_list = [str(item) for item in cast(Sequence[object], value)]
                else:
                    messages_list = [str(value)]
                collected.setdefault(field_name, []).extend(messages_list)
            if collected:
                return collected
    text = str(exc).strip() or "Операция не выполнена."
    if "инвентарный номер" in text.lower():
        return {"inventory_number": [text]}
    return {None: [text]}


def _catalog_error_text(exc: CatalogError) -> str:
    messages_map = _catalog_error_messages(exc)
    all_messages = [
        message for field_messages in messages_map.values() for message in field_messages if message
    ]
    return " ".join(all_messages) or "Операция не выполнена."


class CatalogServiceAdminMixin(UnfoldModelAdmin):
    """Shared Admin behavior for catalog models.

    All create/update writes go through LocalCatalogService in save_form. The
    standard save_model/save_related hooks are no-ops so authors M2M and audit
    are written exactly once by the service. Service validation/conflict
    refusals are converted to form errors by re-rendering the bound form.
    """

    change_form_template = "admin/catalog/change_form.html"
    actions = None

    # ---- service-backed add/change -------------------------------------
    def _save_via_service(self, request: HttpRequest, form: Any, change: bool) -> Model:
        raise NotImplementedError

    def save_form(self, request: HttpRequest, form: Any, change: bool) -> Any:
        try:
            return self._save_via_service(request, form, change)
        except CatalogPermissionError as exc:
            raise PermissionDenied(str(exc)) from exc
        except CatalogError as exc:
            setattr(request, _SERVICE_ERROR_ATTR, _catalog_error_messages(exc))
            raise _ServiceFormRejected from exc

    def save_model(
        self,
        request: HttpRequest,
        obj: Any,
        form: Any,
        change: Any,
    ) -> None:
        # The service already persisted obj (and audit) in save_form.
        del request, obj, form, change

    def save_related(
        self,
        request: HttpRequest,
        form: Any,
        formsets: Sequence[Any],
        change: bool,
    ) -> None:
        # The service already handled M2M (Book.authors); do not bypass it.
        del request, form, formsets, change

    def changeform_view(
        self,
        request: HttpRequest,
        object_id: str | None = None,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        except _ServiceFormRejected:
            return super().changeform_view(request, object_id, form_url, extra_context)

    def get_form(
        self,
        request: HttpRequest,
        obj: Any = None,
        change: bool = False,
        **kwargs: Any,
    ) -> Any:
        get_form_method: Any = super().get_form  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        base_form: Any = get_form_method(request, obj, change=change, **kwargs)
        raw_errors = getattr(request, _SERVICE_ERROR_ATTR, None)
        if not isinstance(raw_errors, dict) or not raw_errors:
            return base_form
        errors = cast(dict[str | None, list[str]], raw_errors)

        def _clean(form_self: Any) -> dict[str, Any]:
            cleaned: Any = base_form.clean(form_self)
            form_fields: dict[str, Any] = getattr(form_self, "fields", {})
            for field_name, field_messages in errors.items():
                target = field_name if field_name in form_fields else None
                for message in field_messages:
                    form_self.add_error(target, message)
            if isinstance(cleaned, dict):
                return cast(dict[str, Any], cleaned)
            return {}

        rejected_form = type(
            "CatalogAdminRejectedForm",
            (base_form,),
            {"clean": _clean},
        )
        return cast(Any, rejected_form)

    # ---- delete/actions are forbidden even for superuser ----------------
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

    def delete_model(self, request: HttpRequest, obj: Any) -> None:
        del request, obj
        raise PermissionDenied("Удаление записей каталога запрещено.")

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> None:
        del request, queryset
        raise PermissionDenied("Удаление записей каталога запрещено.")

    # ---- custom POST staff endpoints ------------------------------------
    def staff_url_prefix(self) -> str:
        opts: Any = self.opts  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        return f"{opts.app_label}_{opts.model_name}"

    def get_staff_urls(self) -> list[URLPattern]:
        prefix = self.staff_url_prefix()
        return [
            path(
                "<path:object_id>/archive/",
                self.admin_site.admin_view(csrf_protect(self._archive_view)),
                name=f"{prefix}_archive",
            ),
            path(
                "<path:object_id>/restore/",
                self.admin_site.admin_view(csrf_protect(self._restore_view)),
                name=f"{prefix}_restore",
            ),
        ]

    def get_urls(self) -> list[URLPattern]:
        return self.get_staff_urls() + super().get_urls()

    def changelist_view(
        self,
        request: HttpRequest,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        if request.method == "POST":
            raise PermissionDenied("Массовые операции над каталогом запрещены.")
        return super().changelist_view(request, extra_context)

    def _require_catalog_staff(self, request: HttpRequest, obj: Any = None) -> None:
        user = request.user
        if not (
            bool(getattr(user, "is_authenticated", False))
            and bool(getattr(user, "is_active", False))
            and bool(getattr(user, "is_staff", False))
        ):
            raise PermissionDenied
        if not bool(self.has_change_permission(request, obj)):  # pyright: ignore[reportUnknownMemberType]
            raise PermissionDenied
        if not user_can_manage_catalog(user):
            raise PermissionDenied

    def _require_catalog_staff_no_obj(self, request: HttpRequest) -> None:
        user = request.user
        if not (
            bool(getattr(user, "is_authenticated", False))
            and bool(getattr(user, "is_active", False))
            and bool(getattr(user, "is_staff", False))
        ):
            raise PermissionDenied
        if not bool(self.has_change_permission(request)):  # pyright: ignore[reportUnknownMemberType]
            raise PermissionDenied
        if not user_can_manage_catalog(user):
            raise PermissionDenied

    def _lookup_staff_object(self, request: HttpRequest, object_id: str) -> Model:
        get_object_method: Any = self.get_object  # pyright: ignore[reportUnknownMemberType]
        obj: Any = get_object_method(request, unquote(object_id))
        if obj is None:
            raise Http404("Запись не найдена.")
        return cast(Model, obj)

    def _change_url(self, obj: Model) -> str:
        return reverse(
            f"admin:{self.staff_url_prefix()}_change",
            args=[obj.pk],
            current_app=self.admin_site.name,
        )

    def _perform_archive_action(self, request: HttpRequest, obj: Any, *, archived: bool) -> None:
        raise NotImplementedError

    def _handle_archive(
        self, request: HttpRequest, object_id: str, *, archived: bool
    ) -> HttpResponse:
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        self._require_catalog_staff_no_obj(request)
        obj = self._lookup_staff_object(request, object_id)
        self._require_catalog_staff(request, obj)
        try:
            self._perform_archive_action(request, obj, archived=archived)
        except CatalogPermissionError as exc:
            raise PermissionDenied(str(exc)) from exc
        except CatalogError as exc:
            messages.error(request, _catalog_error_text(exc))
        except StaffCatalogError as exc:
            messages.error(request, str(exc))
        else:
            if archived:
                messages.success(request, "Запись архивирована.")
            else:
                messages.success(request, "Запись восстановлена.")
        return HttpResponseRedirect(self._change_url(obj))

    def _archive_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        return self._handle_archive(request, object_id, archived=True)

    def _restore_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        return self._handle_archive(request, object_id, archived=False)

    def render_change_form(
        self,
        request: HttpRequest,
        context: dict[str, Any],
        add: bool = False,
        change: bool = False,
        form_url: str = "",
        obj: Any = None,
    ) -> HttpResponse:
        if obj is not None:
            prefix = self.staff_url_prefix()
            context["staff_archive_url"] = reverse(
                f"admin:{prefix}_archive",
                args=[obj.pk],
                current_app=self.admin_site.name,
            )
            context["staff_restore_url"] = reverse(
                f"admin:{prefix}_restore",
                args=[obj.pk],
                current_app=self.admin_site.name,
            )
            context["staff_is_archived"] = getattr(obj, "archived_at", None) is not None
            context.update(self.get_staff_change_context(request, obj, add=add, change=change))
        renderer: Any = super().render_change_form  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        return cast(
            HttpResponse,
            renderer(
                request,
                context,
                add=add,
                change=change,
                form_url=form_url,
                obj=obj,
            ),
        )

    def get_staff_change_context(
        self,
        request: HttpRequest,
        obj: Any,
        *,
        add: bool,
        change: bool,
    ) -> dict[str, Any]:
        del request, obj, add, change
        return {}


__all__ = [
    "CatalogServiceAdminMixin",
    "model_pk",
    "staff_actor",
]
