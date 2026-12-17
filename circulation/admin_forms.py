# ruff: noqa: RUF001
from __future__ import annotations

from typing import Any, cast

from django import forms
from django.db.models import Exists, OuterRef, QuerySet

from catalog.models import BookCopy
from circulation.models import Loan


def available_copies() -> QuerySet[BookCopy]:
    """Presentation-only picker list; CirculationService re-checks availability.

    The condition mirrors INV-04 (non-archived book/copy, OK, no ACTIVE loan) so
    staff do not see obviously unavailable copies in the form. The service is
    the authoritative guard and is called for every submitted issue.
    """

    active_loan = Loan.objects.filter(copy_id=OuterRef("pk"), status=Loan.Status.ACTIVE)
    return (
        BookCopy.objects.filter(
            archived_at__isnull=True,
            status=BookCopy.Status.OK,
            book__archived_at__isnull=True,
        )
        .annotate(_has_active_loan=Exists(active_loan))
        .filter(_has_active_loan=False)
        .select_related("book")
        .order_by("book__title", "inventory_number", "pk")
    )


class ReaderLookupForm(forms.Form):
    username = forms.CharField(
        label="Логин читателя",
        widget=forms.TextInput(
            attrs={
                "autocomplete": "off",
                "autocapitalize": "none",
                "spellcheck": "false",
                "aria-describedby": "id_username_errors",
            }
        ),
        error_messages={"required": "Введите логин читателя."},
    )


class IssueLoanForm(forms.Form):
    reader_username = forms.CharField(
        label="Логин читателя",
        widget=forms.TextInput(
            attrs={
                "autocomplete": "off",
                "autocapitalize": "none",
                "spellcheck": "false",
                "aria-describedby": "id_reader_username_errors",
            }
        ),
        error_messages={"required": "Введите логин читателя."},
    )
    copy = forms.TypedChoiceField(
        label="Экземпляр",
        choices=(),
        coerce=int,
        empty_value=None,
        error_messages={
            "required": "Выберите доступный экземпляр.",
            "invalid_choice": "Экземпляр недоступен для выдачи.",
        },
    )
    due_date = forms.DateField(
        label="Срок возврата",
        widget=forms.DateInput(
            format="%Y-%m-%d",
            attrs={"type": "date", "aria-describedby": "id_due_date_help id_due_date_errors"},
        ),
        error_messages={
            "required": "Укажите срок возврата.",
            "invalid": "Введите корректную дату в формате ГГГГ-ММ-ДД.",
        },
    )

    def __init__(
        self,
        *args: Any,
        copies: QuerySet[BookCopy] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        available = copies if copies is not None else available_copies()
        copy_field = cast(forms.TypedChoiceField, self.fields["copy"])
        copy_field.choices = [
            ("", "— выберите доступный экземпляр —"),
            *((int(copy.pk), f"{copy.book.title} — {copy.inventory_number}") for copy in available),
        ]


class ReturnLoanForm(forms.Form):
    copy_status = forms.ChoiceField(
        label="Состояние экземпляра при возврате",
        choices=(
            (BookCopy.Status.OK.value, "Исправен (OK)"),
            (BookCopy.Status.DAMAGED.value, "Повреждён (DAMAGED)"),
        ),
        widget=forms.RadioSelect(attrs={"aria-describedby": "id_copy_status_errors"}),
        error_messages={
            "required": "Выберите состояние экземпляра.",
            "invalid_choice": "Допустимы только состояния OK или DAMAGED.",
        },
    )
    idempotency_key = forms.UUIDField(
        label="Ключ идемпотентности",
        widget=forms.HiddenInput,
        error_messages={
            "required": "Ключ идемпотентности отсутствует.",
            "invalid": "Некорректный ключ идемпотентности.",
        },
    )


class ReasonForm(forms.Form):
    reason = forms.CharField(
        label="Причина",
        widget=forms.Textarea(
            attrs={
                "rows": 3,
                "aria-describedby": "id_reason_errors",
            }
        ),
        error_messages={"required": "Укажите причину."},
    )

    def clean_reason(self) -> str:
        value = str(self.cleaned_data.get("reason", "")).strip()
        if not value:
            raise forms.ValidationError("Причина не может быть пустой.")
        return value
