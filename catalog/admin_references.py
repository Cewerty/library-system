from __future__ import annotations

from typing import Any

from django import forms
from django.db.models import Model
from django.http import HttpRequest

from catalog.admin_common import CatalogServiceAdminMixin, model_pk, staff_actor
from catalog.contracts import CatalogNotFoundError
from catalog.models import Author, Category
from catalog.services import LocalCatalogService
from config.logging import current_correlation_id


class AuthorAdminForm(forms.ModelForm):  # pyright: ignore[reportMissingTypeArgument]
    class Meta:
        model = Author
        fields = ("name",)


class CategoryAdminForm(forms.ModelForm):  # pyright: ignore[reportMissingTypeArgument]
    class Meta:
        model = Category
        fields = ("name",)


class AuthorAdmin(CatalogServiceAdminMixin):
    form = AuthorAdminForm
    fields = ("name", "archived_at")
    readonly_fields = ("archived_at",)
    list_display = ("name", "archived_at")
    search_fields = ("name",)
    ordering = ("name",)

    def _save_via_service(self, request: HttpRequest, form: Any, change: bool) -> Model:
        cleaned_data: dict[str, Any] = getattr(form, "cleaned_data", {})
        raw_name = cleaned_data.get("name")
        name = raw_name if isinstance(raw_name, str) else ""
        service = LocalCatalogService()
        if change:
            instance: Any = getattr(form, "instance", None)
            raw_pk: object = getattr(instance, "pk", None)
            if not isinstance(raw_pk, int) or isinstance(raw_pk, bool):
                raise CatalogNotFoundError("Автор не найден.")
            return service.update_author(
                staff_actor(request),
                raw_pk,
                name=name,
                correlation_id=current_correlation_id(),
            )
        return service.create_author(
            staff_actor(request),
            name=name,
            correlation_id=current_correlation_id(),
        )

    def _perform_archive_action(self, request: HttpRequest, obj: Any, *, archived: bool) -> None:
        service = LocalCatalogService()
        if archived:
            service.archive_author(
                staff_actor(request),
                model_pk(obj),
                correlation_id=current_correlation_id(),
            )
        else:
            service.restore_author(
                staff_actor(request),
                model_pk(obj),
                correlation_id=current_correlation_id(),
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


class CategoryAdmin(CatalogServiceAdminMixin):
    form = CategoryAdminForm
    fields = ("name", "archived_at")
    readonly_fields = ("archived_at",)
    list_display = ("name", "archived_at")
    search_fields = ("name",)
    ordering = ("name",)

    def _save_via_service(self, request: HttpRequest, form: Any, change: bool) -> Model:
        cleaned_data: dict[str, Any] = getattr(form, "cleaned_data", {})
        raw_name = cleaned_data.get("name")
        name = raw_name if isinstance(raw_name, str) else ""
        service = LocalCatalogService()
        if change:
            instance: Any = getattr(form, "instance", None)
            raw_pk: object = getattr(instance, "pk", None)
            if not isinstance(raw_pk, int) or isinstance(raw_pk, bool):
                raise CatalogNotFoundError("Категория не найдена.")
            return service.update_category(
                staff_actor(request),
                raw_pk,
                name=name,
                correlation_id=current_correlation_id(),
            )
        return service.create_category(
            staff_actor(request),
            name=name,
            correlation_id=current_correlation_id(),
        )

    def _perform_archive_action(self, request: HttpRequest, obj: Any, *, archived: bool) -> None:
        service = LocalCatalogService()
        if archived:
            service.archive_category(
                staff_actor(request),
                model_pk(obj),
                correlation_id=current_correlation_id(),
            )
        else:
            service.restore_category(
                staff_actor(request),
                model_pk(obj),
                correlation_id=current_correlation_id(),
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
