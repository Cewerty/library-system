# ruff: noqa: RUF001
from __future__ import annotations

import re
from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from django.db.models.functions import Lower

from accounts.models import User
from accounts.normalization import normalize_username
from accounts.passwords import (
    LENGTH_MESSAGE,
    validate_password_policy,
)

USERNAME_TAKEN_MESSAGE = "Это имя пользователя уже занято. Выберите другое — регистр букв не важен."
CODE_FORMAT_MESSAGE = (
    "Код недействителен, истёк или уже использован. Получите новый код у библиотекаря."
)
CONFIRM_MISMATCH_MESSAGE = "Пароли не совпадают."
TAKEN_USERNAME_LOOKUP = Lower("username")


def _validate_password_for_form(
    form: forms.Form,
    password: str,
    user: User | None = None,
) -> None:
    try:
        validate_password_policy(password, user=user)
    except ValidationError as exc:
        form.add_error("password", exc)


class OneTimeCodeInput(forms.TextInput):
    """Text input with numeric hints that never echoes the submitted code."""

    def format_value(self, value: object) -> str | None:
        del value
        return None


class RegistrationForm(forms.Form):
    username = forms.CharField(
        max_length=150,
        label="Имя пользователя (username)",
        error_messages={"required": "Введите имя пользователя."},
        widget=forms.TextInput(
            attrs={
                "autocomplete": "username",
                "autocapitalize": "none",
                "spellcheck": "false",
            }
        ),
    )
    last_name = forms.CharField(
        max_length=150,
        label="Фамилия",
        error_messages={"required": "Укажите фамилию."},
        widget=forms.TextInput(attrs={"autocomplete": "family-name"}),
    )
    first_name = forms.CharField(
        max_length=150,
        label="Имя",
        error_messages={"required": "Укажите имя."},
        widget=forms.TextInput(attrs={"autocomplete": "given-name"}),
    )
    patronymic = forms.CharField(
        max_length=150,
        required=False,
        label="Отчество (необязательно)",
        widget=forms.TextInput(attrs={"autocomplete": "additional-name"}),
    )
    faculty = forms.CharField(
        max_length=255,
        label="Отделение / корпус",
        error_messages={"required": "Укажите отделение или корпус."},
        widget=forms.TextInput(
            attrs={
                "autocomplete": "organization",
                "list": "college-divisions-list",
                "data-action": "input->directory-filter#filter change->directory-filter#filter",
            }
        ),
    )
    group = forms.CharField(
        max_length=64,
        label="Группа",
        error_messages={"required": "Укажите группу."},
        widget=forms.TextInput(attrs={"autocomplete": "off", "list": "college-groups-list"}),
    )
    password = forms.CharField(
        label="Пароль",
        strip=False,
        help_text=(
            "От 15 до 128 символов; пробелы и Unicode допустимы. "
            "Вставка и менеджеры паролей поддерживаются."
        ),
        error_messages={"required": "Введите пароль."},
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    confirm_password = forms.CharField(
        label="Повторите пароль",
        strip=False,
        error_messages={"required": "Повторите пароль."},
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def clean_username(self) -> str:
        value = str(self.cleaned_data.get("username", "")).strip()
        if not value:
            raise forms.ValidationError("Введите имя пользователя.")
        normalized = normalize_username(value)
        exists = (
            User.objects.annotate(_ci_username=TAKEN_USERNAME_LOOKUP)
            .filter(_ci_username=normalized)
            .exists()
        )
        if exists:
            raise forms.ValidationError(USERNAME_TAKEN_MESSAGE)
        return value

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean()
        if cleaned is None:
            return {}
        for field_name in ("last_name", "first_name", "faculty", "group"):
            value = cleaned.get(field_name)
            if isinstance(value, str):
                cleaned[field_name] = value.strip()
        patronymic = cleaned.get("patronymic")
        if isinstance(patronymic, str):
            cleaned["patronymic"] = patronymic.strip()

        password = cleaned.get("password")
        confirm_password = cleaned.get("confirm_password")
        if (
            isinstance(password, str)
            and isinstance(confirm_password, str)
            and password != confirm_password
        ):
            self.add_error("confirm_password", CONFIRM_MISMATCH_MESSAGE)

        if isinstance(password, str) and password:
            candidate = User(
                username=str(cleaned.get("username", "")),
                first_name=str(cleaned.get("first_name", "")),
                last_name=str(cleaned.get("last_name", "")),
                patronymic=str(cleaned.get("patronymic", "")),
                faculty=str(cleaned.get("faculty", "")),
                group=str(cleaned.get("group", "")),
            )
            _validate_password_for_form(self, password, candidate)
        return cleaned


class LoginForm(forms.Form):
    username = forms.CharField(
        max_length=150,
        label="Имя пользователя (username)",
        error_messages={"required": "Введите имя пользователя."},
        widget=forms.TextInput(
            attrs={
                "autocomplete": "username",
                "autocapitalize": "none",
                "spellcheck": "false",
            }
        ),
    )
    password = forms.CharField(
        label="Пароль",
        strip=False,
        error_messages={"required": "Введите пароль."},
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )
    next = forms.CharField(widget=forms.HiddenInput, required=False)


class RecoveryForm(forms.Form):
    code = forms.CharField(
        label="Код восстановления",
        strip=False,
        max_length=64,
        help_text=(
            "Ровно 8 цифр; ведущие нули допускаются. Код не сохраняется в форме после ошибки."
        ),
        error_messages={"required": "Введите код восстановления."},
        widget=OneTimeCodeInput(
            attrs={
                "inputmode": "numeric",
                "autocomplete": "one-time-code",
                "autocapitalize": "characters",
                "spellcheck": "false",
            }
        ),
    )
    password = forms.CharField(
        label="Новый пароль",
        strip=False,
        help_text=(
            "От 15 до 128 символов; пробелы и Unicode допустимы. "
            "Вставка и менеджеры паролей поддерживаются."
        ),
        error_messages={"required": "Введите новый пароль."},
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    confirm_password = forms.CharField(
        label="Повторите новый пароль",
        strip=False,
        error_messages={"required": "Повторите новый пароль."},
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def clean_code(self) -> str:
        value = str(self.cleaned_data.get("code", ""))
        if not re.fullmatch(r"[0-9]{8}", value):
            raise forms.ValidationError(CODE_FORMAT_MESSAGE)
        return value

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean()
        if cleaned is None:
            return {}
        password = cleaned.get("password")
        confirm_password = cleaned.get("confirm_password")
        if (
            isinstance(password, str)
            and isinstance(confirm_password, str)
            and password != confirm_password
        ):
            self.add_error("confirm_password", CONFIRM_MISMATCH_MESSAGE)
        if isinstance(password, str) and password:
            _validate_password_for_form(self, password)
        return cleaned


__all__ = [
    "CODE_FORMAT_MESSAGE",
    "LENGTH_MESSAGE",
    "LoginForm",
    "OneTimeCodeInput",
    "RecoveryForm",
    "RegistrationForm",
]
