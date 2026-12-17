from __future__ import annotations

import re
from typing import Any

from django import forms

COMMON_DEMO_PASSWORDS = frozenset(
    {
        "123456789012345",
        "1234567890123456",
        "passwordpassword",
        "qwertyuiopasdfgh",
        "qwertyuiopasdfghjkl",
    }
)
TAKEN_USERNAMES = frozenset({"demo_reader", "taken_user"})
PASSWORD_HINT = (
    "От 15 до 128 символов; пробелы и Unicode допустимы. "
    "Вставка и менеджеры паролей поддерживаются."
)
CODE_PATTERN = re.compile(r"^[0-9]{8}$")


def validate_new_password(password: str) -> None:
    length = len(password)
    if length < 15 or length > 128:
        raise forms.ValidationError(
            "Пароль должен содержать от 15 до 128 символов. Пробелы и Unicode допустимы; "
            "ограничений на состав символов нет."
        )
    if password.lower() in COMMON_DEMO_PASSWORDS:
        raise forms.ValidationError("Этот пароль слишком распространён. Выберите другой.")


class OneTimeCodeInput(forms.TextInput):
    """Text input with numeric keyboard hints that never echoes the code value."""

    def format_value(self, value: object) -> str | None:
        return None


class ReferenceForm(forms.Form):
    username = forms.CharField(
        max_length=150,
        label="Имя пользователя (username)",
        error_messages={"required": "Введите имя пользователя."},
        widget=forms.TextInput(
            attrs={"autocomplete": "username", "autocapitalize": "none", "spellcheck": "false"}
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
        label="Факультет",
        error_messages={"required": "Укажите факультет."},
        widget=forms.TextInput(attrs={"autocomplete": "organization"}),
    )
    group = forms.CharField(
        max_length=64,
        label="Группа",
        error_messages={"required": "Укажите группу."},
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )
    password = forms.CharField(
        label="Пароль",
        strip=False,
        help_text=PASSWORD_HINT,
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
        if value.lower() in TAKEN_USERNAMES:
            raise forms.ValidationError(
                "Это имя пользователя уже занято. Выберите другое — регистр букв не важен."
            )
        return value

    def clean_password(self) -> str:
        value = str(self.cleaned_data.get("password", ""))
        validate_new_password(value)
        return value

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean()
        if cleaned is None:
            return {}
        username = str(cleaned.get("username", "")).lower()
        if username == "server_error":
            raise forms.ValidationError(
                "Не удалось обработать форму. Проверьте данные и попробуйте снова."
            )
        password = cleaned.get("password")
        confirm_password = cleaned.get("confirm_password")
        if (
            isinstance(password, str)
            and isinstance(confirm_password, str)
            and password != confirm_password
        ):
            self.add_error("confirm_password", "Пароли не совпадают.")
        return cleaned


class RecoveryReferenceForm(forms.Form):
    code = forms.CharField(
        label="Код восстановления",
        strip=False,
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
        help_text=PASSWORD_HINT,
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
        if not CODE_PATTERN.fullmatch(value) or value != "00123456":
            raise forms.ValidationError(
                "Код недействителен, истёк или уже использован. Получите новый код у библиотекаря."
            )
        return value

    def clean_password(self) -> str:
        value = str(self.cleaned_data.get("password", ""))
        validate_new_password(value)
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
            self.add_error("confirm_password", "Пароли не совпадают.")
        return cleaned
