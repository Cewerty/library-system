from __future__ import annotations

from collections.abc import Iterable
from typing import Any, cast

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Model, Q
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)
from django.urls import URLPattern, path, reverse
from django.views.decorators.csrf import csrf_protect

from catalog.admin_common import (
    CatalogServiceAdminMixin,
    model_pk,
    staff_actor,
)
from catalog.contracts import CatalogNotFoundError, CatalogValidationError
from catalog.models import Author, Book, BookCopy, Category
from catalog.services import LocalCatalogService
from config.logging import current_correlation_id
from web.staff_catalog import (
    StaffCatalogError,
    archive_book,
    archive_book_copy,
    restore_book,
    restore_book_copy,
    transition_book_copy,
)


def _text(cleaned_data: dict[str, Any], field_name: str) -> str:
    value = cleaned_data.get(field_name)
    return value if isinstance(value, str) else ""


class BookAdminForm(forms.ModelForm):  # pyright: ignore[reportMissingTypeArgument]
    class Meta:
        model = Book
        fields = ("title", "category", "isbn", "authors")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)  # pyright: ignore[reportUnknownMemberType]
        instance: Any = getattr(self, "instance", None)
        if not isinstance(instance, Book) or instance.pk is None:
            category_qs = Category.objects.filter(archived_at__isnull=True)
            author_qs = Author.objects.filter(archived_at__isnull=True)
        else:
            category_qs = Category.objects.filter(
                Q(archived_at__isnull=True) | Q(pk=instance.category_id)
            )
            existing_author_ids = list(instance.authors.values_list("id", flat=True))
            author_qs = Author.objects.filter(
                Q(archived_at__isnull=True) | Q(pk__in=existing_author_ids)
            )
        fields: dict[str, Any] = cast(dict[str, Any], getattr(self, "fields", {}))
        fields["category"].queryset = category_qs.order_by("name")
        fields["authors"].queryset = author_qs.order_by("name")


class BookCopyAdminForm(forms.ModelForm):  # pyright: ignore[reportMissingTypeArgument]
    class Meta:
        model = BookCopy
        fields = ("book", "inventory_number")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)  # pyright: ignore[reportUnknownMemberType]
        instance: Any = getattr(self, "instance", None)
        if not isinstance(instance, BookCopy) or instance.pk is None:
            book_qs = Book.objects.filter(archived_at__isnull=True)
        else:
            book_qs = Book.objects.filter(Q(archived_at__isnull=True) | Q(pk=instance.book_id))
        fields: dict[str, Any] = cast(dict[str, Any], getattr(self, "fields", {}))
        fields["book"].queryset = book_qs.order_by("title")


class BookCopyStatusForm(forms.Form):
    target_status = forms.ChoiceField(choices=BookCopy.Status.choices)


class BookAdmin(CatalogServiceAdminMixin):
    form = BookAdminForm
    fields = ("title", "category", "isbn", "authors", "archived_at")
    readonly_fields = ("archived_at",)
    filter_horizontal = ("authors",)
    list_display = ("title", "category", "isbn", "archived_at")
    list_select_related = ("category",)
    search_fields = ("title", "isbn")
    ordering = ("title", "pk")

    def _save_via_service(self, request: HttpRequest, form: Any, change: bool) -> Model:
        cleaned: dict[str, Any] = cast(dict[str, Any], getattr(form, "cleaned_data", {}))
        title = _text(cleaned, "title")
        isbn = _text(cleaned, "isbn")
        raw_category = cleaned.get("category")
        if not isinstance(raw_category, Category):
            raise CatalogValidationError({"category": ["Категория обязательна."]})
        raw_authors = cleaned.get("authors")
        author_ids: list[int] = []
        if raw_authors is not None:
            for author in cast(Iterable[Author], raw_authors):
                raw_author_pk: object = author.pk
                if isinstance(raw_author_pk, int) and not isinstance(raw_author_pk, bool):
                    author_ids.append(raw_author_pk)
        service = LocalCatalogService()
        if change:
            instance: Any = getattr(form, "instance", None)
            raw_pk: object = getattr(instance, "pk", None)
            if not isinstance(raw_pk, int) or isinstance(raw_pk, bool):
                raise CatalogNotFoundError("Книга не найдена.")
            return service.update_book(
                staff_actor(request),
                raw_pk,
                title=title,
                category_id=int(raw_category.pk),
                author_ids=author_ids,
                isbn=isbn,
                correlation_id=current_correlation_id(),
            )
        return service.create_book(
            staff_actor(request),
            title=title,
            category_id=int(raw_category.pk),
            author_ids=author_ids,
            isbn=isbn,
            correlation_id=current_correlation_id(),
        )

    def _perform_archive_action(self, request: HttpRequest, obj: Any, *, archived: bool) -> None:
        if archived:
            archive_book(
                staff_actor(request), model_pk(obj), correlation_id=current_correlation_id()
            )
        else:
            restore_book(
                staff_actor(request), model_pk(obj), correlation_id=current_correlation_id()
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


class BookCopyAdmin(CatalogServiceAdminMixin):
    form = BookCopyAdminForm
    fields = ("book", "inventory_number", "status", "archived_at")
    readonly_fields = ("status", "archived_at")
    list_display = ("inventory_number", "book", "status", "archived_at")
    list_select_related = ("book",)
    search_fields = ("inventory_number", "book__title")
    ordering = ("inventory_number",)

    def _save_via_service(self, request: HttpRequest, form: Any, change: bool) -> Model:
        cleaned: dict[str, Any] = cast(dict[str, Any], getattr(form, "cleaned_data", {}))
        raw_book = cleaned.get("book")
        if not isinstance(raw_book, Book):
            raise CatalogValidationError({"book": ["Книга обязательна."]})
        inventory_number = _text(cleaned, "inventory_number")
        service = LocalCatalogService()
        if change:
            instance: Any = getattr(form, "instance", None)
            raw_pk: object = getattr(instance, "pk", None)
            if not isinstance(raw_pk, int) or isinstance(raw_pk, bool):
                raise CatalogNotFoundError("Экземпляр не найден.")
            return service.update_book_copy_metadata(
                staff_actor(request),
                raw_pk,
                book_id=int(raw_book.pk),
                inventory_number=inventory_number,
                correlation_id=current_correlation_id(),
            )
        return service.create_book_copy(
            staff_actor(request),
            book_id=int(raw_book.pk),
            inventory_number=inventory_number,
            correlation_id=current_correlation_id(),
        )

    def _perform_archive_action(self, request: HttpRequest, obj: Any, *, archived: bool) -> None:
        if archived:
            archive_book_copy(
                staff_actor(request), model_pk(obj), correlation_id=current_correlation_id()
            )
        else:
            restore_book_copy(
                staff_actor(request), model_pk(obj), correlation_id=current_correlation_id()
            )

    def get_staff_urls(self) -> list[URLPattern]:
        prefix = self.staff_url_prefix()
        return [
            *super().get_staff_urls(),
            path(
                "<path:object_id>/status/",
                self.admin_site.admin_view(csrf_protect(self._status_view)),
                name=f"{prefix}_change_status",
            ),
        ]

    def _status_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        self._require_catalog_staff_no_obj(request)
        obj = self._lookup_staff_object(request, object_id)
        self._require_catalog_staff(request, obj)
        form = BookCopyStatusForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Некорректный статус экземпляра.")
            return HttpResponseRedirect(self._change_url(obj))
        target_status = form.cleaned_data.get("target_status")
        if not isinstance(target_status, str):
            messages.error(request, "Некорректный статус экземпляра.")
            return HttpResponseRedirect(self._change_url(obj))
        try:
            transition_book_copy(
                staff_actor(request),
                model_pk(obj),
                target_status=target_status,
                correlation_id=current_correlation_id(),
            )
        except PermissionDenied:
            raise
        except StaffCatalogError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Статус экземпляра изменён.")
        return HttpResponseRedirect(self._change_url(obj))

    def get_staff_change_context(
        self,
        request: HttpRequest,
        obj: Any,
        *,
        add: bool,
        change: bool,
    ) -> dict[str, Any]:
        del request, add, change
        if obj is None:
            return {}
        prefix = self.staff_url_prefix()
        return {
            "staff_status_url": reverse(
                f"admin:{prefix}_change_status",
                args=[obj.pk],
                current_app=self.admin_site.name,
            ),
            "staff_status_choices": BookCopy.Status.choices,
            "staff_status_value": getattr(obj, "status", ""),
        }
