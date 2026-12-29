# ruff: noqa: RUF001
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, cast
from uuid import UUID, uuid4

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import URLPattern, path, reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from unfold.admin import ModelAdmin  # pyright: ignore[reportMissingTypeStubs]

from accounts.models import User
from catalog.models import BookCopy
from circulation.constants import CLUB_TZ
from circulation.contracts import (
    CirculationConflictError,
    CirculationError,
    CirculationNotFoundError,
    CirculationValidationError,
    InactiveReaderError,
    OverdueLoanBlockError,
    ReturnIdempotencyConflictError,
)
from circulation.models import Loan
from circulation.permissions import require_operator
from circulation.queries import (
    ReaderDetails,
    active_loans,
    default_due_date,
    overdue_loans,
    reader_by_username,
)
from circulation.services import CirculationService
from config.logging import current_correlation_id

from .admin_forms import (
    IssueLoanForm,
    ReaderLookupForm,
    ReasonForm,
    ReturnLoanForm,
    available_copies,
)

# Imported after relative import grouping to keep the public admin module tidy.
__all__ = ["LoanAdmin"]


@dataclass(frozen=True, slots=True)
class LoanRow:
    loan: Loan
    is_overdue: bool


@dataclass(frozen=True, slots=True)
class ErrorMapping:
    status: int
    field: str | None
    message: str


def _reader_full_name(reader: ReaderDetails) -> str:
    parts = [reader.last_name, reader.first_name, reader.patronymic]
    return " ".join(part for part in parts if part)


def _operator_has_permission(user: object, perm: str) -> bool:
    if not isinstance(user, User) or not user.is_active or not user.is_staff:
        return False
    try:
        require_operator(user)
    except PermissionDenied:
        return False
    return bool(user.has_perm(perm))


def _map_error(exc: CirculationError, *, context: str) -> ErrorMapping:
    if isinstance(exc, ReturnIdempotencyConflictError):
        return ErrorMapping(
            status=409,
            field=None,
            message=(
                "Ключ идемпотентности уже использован с другими параметрами "
                "возврата (другой заём или состояние экземпляра)."
            ),
        )
    if isinstance(exc, InactiveReaderError):
        return ErrorMapping(
            status=409,
            field="reader_username",
            message="Читатель деактивирован: новая выдача запрещена.",
        )
    if isinstance(exc, OverdueLoanBlockError):
        return ErrorMapping(
            status=409,
            field=None,
            message="У читателя есть просроченный активный заём: выдача заблокирована.",
        )
    if isinstance(exc, CirculationNotFoundError):
        if context == "issue":
            return ErrorMapping(
                status=400,
                field="reader_username",
                message="Читатель с таким логином не найден.",
            )
        return ErrorMapping(status=404, field=None, message="Запись не найдена.")
    if isinstance(exc, CirculationValidationError):
        return ErrorMapping(
            status=400,
            field=None,
            message="Операция отклонена: проверьте введённые данные и срок возврата.",
        )
    if isinstance(exc, CirculationConflictError):
        return ErrorMapping(
            status=409,
            field=None,
            message=(
                "Операция конфликтует с текущим состоянием займа или экземпляра. "
                "Обновите страницу и проверьте данные."
            ),
        )
    return ErrorMapping(
        status=400,
        field=None,
        message="Операция отклонена.",
    )


@admin.register(Loan)
class LoanAdmin(ModelAdmin):
    """Read-only Loan administration with guarded staff action screens."""

    list_display = (
        "id",
        "reader_display",
        "copy_display",
        "issued_at",
        "due_date",
        "status",
        "closed_at",
    )
    list_filter = ("status",)
    search_fields = (
        "reader__username",
        "reader__last_name",
        "copy__inventory_number",
        "copy__book__title",
    )
    ordering = ("due_date", "id")
    list_select_related = ("reader", "copy__book")
    fields = (
        "id",
        "copy_display",
        "reader_display",
        "issued_at",
        "due_date",
        "status",
        "closed_at",
        "cancellation_reason",
    )
    readonly_fields = fields
    change_list_template = "admin/circulation/loan/change_list.html"
    change_form_template = "admin/circulation/loan/change_form.html"
    actions: Any = None

    def get_queryset(self, request: HttpRequest) -> QuerySet[Loan]:
        return Loan.objects.select_related("reader", "copy__book")

    @admin.display(description="Читатель", ordering="reader__username")
    def reader_display(self, obj: Loan) -> str:
        reader = obj.reader
        return f"{reader.username} — {reader.last_name} {reader.first_name}"

    @admin.display(description="Экземпляр", ordering="copy__inventory_number")
    def copy_display(self, obj: Loan) -> str:
        return f"{obj.copy.inventory_number} — {obj.copy.book.title}"

    # Direct Loan add/change/delete is forbidden for every role, including
    # superuser: all mutations must go through CirculationService actions.
    def has_module_permission(self, request: HttpRequest) -> bool:
        return _operator_has_permission(request.user, "circulation.view_loan")

    def has_view_permission(self, request: HttpRequest, obj: Loan | None = None) -> bool:
        return _operator_has_permission(request.user, "circulation.view_loan")

    def has_add_permission(self, request: HttpRequest, obj: Loan | None = None) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Loan | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Loan | None = None) -> bool:
        return False

    def get_readonly_fields(self, request: HttpRequest, obj: Loan | None = None) -> tuple[str, ...]:
        return tuple(str(field) for field in self.readonly_fields)

    def save_model(self, request: HttpRequest, obj: Any, form: Any, change: bool) -> None:
        raise PermissionDenied("Прямое сохранение займа запрещено; используйте действия.")

    def delete_model(self, request: HttpRequest, obj: Any) -> None:
        raise PermissionDenied("Удаление займа запрещено.")

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Loan]) -> None:
        raise PermissionDenied("Удаление займов запрещено.")

    def save_formset(self, request: HttpRequest, form: Any, formset: Any, change: bool) -> None:
        raise PermissionDenied("Прямое сохранение связанных записей запрещено.")

    # ------------------------------------------------------------------
    # Guarded staff screens (all on the same admin.site)
    # ------------------------------------------------------------------

    def get_urls(self) -> list[URLPattern]:
        urls = super().get_urls()
        custom: list[URLPattern] = [
            path(
                "issue/",
                self._protected(self.issue_view),
                name="circulation_loan_issue",
            ),
            path(
                "reader-lookup/",
                self._protected(self.reader_lookup_view),
                name="circulation_loan_reader_lookup",
            ),
            path(
                "active/",
                self._protected(self.active_loans_view),
                name="circulation_loan_active",
            ),
            path(
                "overdue/",
                self._protected(self.overdue_loans_view),
                name="circulation_loan_overdue",
            ),
            path(
                "return/<int:loan_id>/",
                self._protected(self.return_view),
                name="circulation_loan_return",
            ),
            path(
                "lost/<int:loan_id>/",
                self._protected(self.lost_view),
                name="circulation_loan_lost",
            ),
            path(
                "cancel/<int:loan_id>/",
                self._protected(self.cancel_view),
                name="circulation_loan_cancel",
            ),
            path(
                "reverse-return/<int:loan_id>/",
                self._protected(self.reverse_return_view),
                name="circulation_loan_reverse_return",
            ),
        ]
        return custom + urls

    def _protected(self, view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
        protected = csrf_protect(require_http_methods(["GET", "POST"])(view))
        return self.admin_site.admin_view(protected)

    def _require_operator(self, request: HttpRequest, perm: str) -> User:
        user = request.user
        if not _operator_has_permission(user, perm):
            raise PermissionDenied("Недостаточно прав для операции.")
        return cast(User, user)

    def _render(
        self,
        request: HttpRequest,
        template: str,
        context: dict[str, Any],
        *,
        status: int = 200,
    ) -> TemplateResponse:
        merged: dict[str, Any] = {
            **self.admin_site.each_context(request),
            **context,
        }
        return TemplateResponse(request, template, merged, status=status)

    def _issue_loan(self, actor: User, form: IssueLoanForm) -> Loan:
        reader_username = cast(str, form.cleaned_data["reader_username"])
        copy_id = cast(int, form.cleaned_data["copy"])
        due_date = cast(date, form.cleaned_data["due_date"])
        reader = reader_by_username(actor, reader_username)
        return CirculationService().issue_loan(
            actor,
            reader_id=reader.reader_id,
            copy_id=copy_id,
            due_date=due_date,
            correlation_id=current_correlation_id(),
        )

    def issue_view(self, request: HttpRequest) -> HttpResponse:
        actor = self._require_operator(request, "circulation.add_loan")
        copies = available_copies()
        if request.method == "GET":
            initial: dict[str, object] = {"due_date": default_due_date()}
            prefilled_username = request.GET.get("reader_username", "").strip()
            if prefilled_username:
                initial["reader_username"] = prefilled_username
            form = IssueLoanForm(copies=copies, initial=initial)
            return self._render(
                request,
                "admin/circulation/loan/issue.html",
                {
                    "title": "Выдача займа",
                    "form": form,
                    "has_available_copies": copies.exists(),
                },
            )
        form = IssueLoanForm(request.POST, copies=copies)
        if not form.is_valid():
            return self._render(
                request,
                "admin/circulation/loan/issue.html",
                {
                    "title": "Выдача займа",
                    "form": form,
                    "has_available_copies": copies.exists(),
                },
                status=400,
            )
        try:
            loan = self._issue_loan(actor, form)
        except CirculationError as exc:
            mapping = _map_error(exc, context="issue")
            if mapping.field is not None:
                form.add_error(mapping.field, mapping.message)
            else:
                form.add_error(None, mapping.message)
            return self._render(
                request,
                "admin/circulation/loan/issue.html",
                {
                    "title": "Выдача займа",
                    "form": form,
                    "has_available_copies": copies.exists(),
                },
                status=mapping.status,
            )
        reader_username = cast(str, form.cleaned_data["reader_username"])
        messages.success(request, f"Заём №{loan.pk} выдан читателю {reader_username}.")
        return redirect(reverse("admin:circulation_loan_change", args=[loan.pk]))

    def reader_lookup_view(self, request: HttpRequest) -> HttpResponse:
        actor = self._require_operator(request, "circulation.view_loan")
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])
        reader: ReaderDetails | None = None
        form = ReaderLookupForm(request.GET or None)
        searched = "username" in request.GET
        if searched and form.is_valid():
            username = cast(str, form.cleaned_data["username"])
            try:
                reader = reader_by_username(actor, username)
            except CirculationNotFoundError:
                form.add_error("username", "Читатель с таким логином не найден.")
        context: dict[str, Any] = {
            "title": "Поиск читателя",
            "form": form,
            "reader": reader,
            "reader_full_name": _reader_full_name(reader) if reader is not None else "",
            "searched": searched,
        }
        return self._render(request, "admin/circulation/loan/reader_lookup.html", context)

    def _loan_rows(self, queryset: QuerySet[Loan], *, today: date) -> list[LoanRow]:
        return [
            LoanRow(loan=loan, is_overdue=loan.due_date < today)
            for loan in queryset.select_related("reader", "copy__book")
        ]

    def active_loans_view(self, request: HttpRequest) -> HttpResponse:
        actor = self._require_operator(request, "circulation.view_loan")
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])
        today = timezone.now().astimezone(CLUB_TZ).date()
        rows = self._loan_rows(active_loans(actor), today=today)
        return self._render(
            request,
            "admin/circulation/loan/loans_active.html",
            {
                "title": "Активные займы",
                "rows": rows,
                "empty_message": "Активных займов нет.",
                "today": today,
            },
        )

    def overdue_loans_view(self, request: HttpRequest) -> HttpResponse:
        actor = self._require_operator(request, "circulation.view_loan")
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])
        today = timezone.now().astimezone(CLUB_TZ).date()
        rows = self._loan_rows(overdue_loans(actor), today=today)
        return self._render(
            request,
            "admin/circulation/loan/loans_overdue.html",
            {
                "title": "Просроченные займы",
                "rows": rows,
                "empty_message": "Просроченных займов нет.",
                "today": today,
            },
        )

    def _get_loan(self, loan_id: int) -> Loan:
        return get_object_or_404(
            Loan.objects.select_related("reader", "copy__book"),
            pk=loan_id,
        )

    def return_view(self, request: HttpRequest, loan_id: int) -> HttpResponse:
        actor = self._require_operator(request, "circulation.change_loan")
        loan = self._get_loan(loan_id)
        if request.method == "GET":
            form = ReturnLoanForm(
                initial={
                    "copy_status": BookCopy.Status.OK.value,
                    "idempotency_key": str(uuid4()),
                }
            )
            return self._render(
                request,
                "admin/circulation/loan/return.html",
                {"title": f"Возврат займа №{loan.pk}", "form": form, "loan": loan},
            )
        form = ReturnLoanForm(request.POST)
        if not form.is_valid():
            return self._render(
                request,
                "admin/circulation/loan/return.html",
                {"title": f"Возврат займа №{loan.pk}", "form": form, "loan": loan},
                status=400,
            )
        copy_status = cast(str, form.cleaned_data["copy_status"])
        idempotency_key = cast(UUID, form.cleaned_data["idempotency_key"])
        try:
            result = CirculationService().return_loan(
                actor,
                loan_id=int(loan.pk),
                copy_status=copy_status,
                idempotency_key=idempotency_key,
                correlation_id=current_correlation_id(),
            )
        except CirculationError as exc:
            mapping = _map_error(exc, context="return")
            form.add_error(None, mapping.message)
            return self._render(
                request,
                "admin/circulation/loan/return.html",
                {"title": f"Возврат займа №{loan.pk}", "form": form, "loan": loan},
                status=mapping.status,
            )
        if result.replayed:
            messages.info(
                request,
                "Повтор возврата с тем же ключом: результат уже сохранён, "
                "повторных изменений и аудита нет.",
            )
        else:
            messages.success(
                request,
                f"Возврат займа №{result.loan_id} оформлен. Состояние экземпляра: "
                f"{result.copy_status}.",
            )
        return redirect(reverse("admin:circulation_loan_change", args=[loan.pk]))

    def lost_view(self, request: HttpRequest, loan_id: int) -> HttpResponse:
        actor = self._require_operator(request, "circulation.change_loan")
        loan = self._get_loan(loan_id)
        if request.method == "GET":
            return self._render(
                request,
                "admin/circulation/loan/confirm_lost.html",
                {"title": f"Отметить потерю займа №{loan.pk}", "loan": loan},
            )
        try:
            CirculationService().mark_loan_lost(
                actor,
                loan_id=int(loan.pk),
                correlation_id=current_correlation_id(),
            )
        except CirculationError as exc:
            mapping = _map_error(exc, context="lost")
            return self._render(
                request,
                "admin/circulation/loan/confirm_lost.html",
                {
                    "title": f"Отметить потерю займа №{loan.pk}",
                    "loan": loan,
                    "error_message": mapping.message,
                },
                status=mapping.status,
            )
        messages.success(request, f"Заём №{loan.pk} отмечен как утерянный.")
        return redirect(reverse("admin:circulation_loan_change", args=[loan.pk]))

    def cancel_view(self, request: HttpRequest, loan_id: int) -> HttpResponse:
        actor = self._require_operator(request, "circulation.change_loan")
        loan = self._get_loan(loan_id)
        if request.method == "GET":
            form = ReasonForm()
            return self._render(
                request,
                "admin/circulation/loan/reason_form.html",
                {
                    "title": f"Отмена выдачи займа №{loan.pk}",
                    "form": form,
                    "loan": loan,
                    "action_url": reverse("admin:circulation_loan_cancel", args=[loan.pk]),
                    "submit_label": "Отменить выдачу",
                },
            )
        form = ReasonForm(request.POST)
        if not form.is_valid():
            return self._render(
                request,
                "admin/circulation/loan/reason_form.html",
                {
                    "title": f"Отмена выдачи займа №{loan.pk}",
                    "form": form,
                    "loan": loan,
                    "action_url": reverse("admin:circulation_loan_cancel", args=[loan.pk]),
                    "submit_label": "Отменить выдачу",
                },
                status=400,
            )
        reason = cast(str, form.cleaned_data["reason"])
        try:
            CirculationService().cancel_loan(
                actor,
                loan_id=int(loan.pk),
                reason=reason,
                correlation_id=current_correlation_id(),
            )
        except CirculationError as exc:
            mapping = _map_error(exc, context="cancel")
            form.add_error(None if mapping.field is None else mapping.field, mapping.message)
            return self._render(
                request,
                "admin/circulation/loan/reason_form.html",
                {
                    "title": f"Отмена выдачи займа №{loan.pk}",
                    "form": form,
                    "loan": loan,
                    "action_url": reverse("admin:circulation_loan_cancel", args=[loan.pk]),
                    "submit_label": "Отменить выдачу",
                },
                status=mapping.status,
            )
        messages.success(request, f"Выдача займа №{loan.pk} отменена.")
        return redirect(reverse("admin:circulation_loan_change", args=[loan.pk]))

    def reverse_return_view(self, request: HttpRequest, loan_id: int) -> HttpResponse:
        actor = self._require_operator(request, "circulation.change_loan")
        loan = self._get_loan(loan_id)
        if request.method == "GET":
            form = ReasonForm()
            return self._render(
                request,
                "admin/circulation/loan/reason_form.html",
                {
                    "title": f"Компенсация возврата займа №{loan.pk}",
                    "form": form,
                    "loan": loan,
                    "action_url": reverse("admin:circulation_loan_reverse_return", args=[loan.pk]),
                    "submit_label": "Компенсировать возврат",
                },
            )
        form = ReasonForm(request.POST)
        if not form.is_valid():
            return self._render(
                request,
                "admin/circulation/loan/reason_form.html",
                {
                    "title": f"Компенсация возврата займа №{loan.pk}",
                    "form": form,
                    "loan": loan,
                    "action_url": reverse("admin:circulation_loan_reverse_return", args=[loan.pk]),
                    "submit_label": "Компенсировать возврат",
                },
                status=400,
            )
        reason = cast(str, form.cleaned_data["reason"])
        try:
            CirculationService().reverse_return(
                actor,
                loan_id=int(loan.pk),
                reason=reason,
                correlation_id=current_correlation_id(),
            )
        except CirculationError as exc:
            mapping = _map_error(exc, context="reverse")
            form.add_error(None if mapping.field is None else mapping.field, mapping.message)
            return self._render(
                request,
                "admin/circulation/loan/reason_form.html",
                {
                    "title": f"Компенсация возврата займа №{loan.pk}",
                    "form": form,
                    "loan": loan,
                    "action_url": reverse("admin:circulation_loan_reverse_return", args=[loan.pk]),
                    "submit_label": "Компенсировать возврат",
                },
                status=mapping.status,
            )
        messages.success(
            request,
            f"Возврат займа №{loan.pk} компенсирован: заём снова активен.",
        )
        return redirect(reverse("admin:circulation_loan_change", args=[loan.pk]))
