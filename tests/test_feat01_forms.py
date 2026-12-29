# ruff: noqa: RUF001
from __future__ import annotations

from typing import Any

import pytest

from accounts.forms import RecoveryForm, RegistrationForm
from tests.feat01.helpers import VALID_PASSWORD, VALID_REGISTRATION

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _length_only_validators(settings: Any) -> None:
    settings.AUTH_PASSWORD_VALIDATORS = [
        {"NAME": "accounts.passwords.PasswordLengthValidator"},
    ]


def test_recovery_form_accepts_eight_digits_with_leading_zero_and_unicode_spaces() -> None:
    form = RecoveryForm(
        {
            "code": "00123456",
            "password": "пароль с пробелами 🔐 2026",
            "confirm_password": "пароль с пробелами 🔐 2026",
        }
    )
    assert form.is_valid(), form.errors


@pytest.mark.parametrize("code", ["1234567", "123456789", "abcdefgh", "0012345x", " 00123456", ""])
def test_recovery_form_rejects_malformed_code(code: str) -> None:
    form = RecoveryForm(
        {
            "code": code,
            "password": VALID_PASSWORD,
            "confirm_password": VALID_PASSWORD,
        }
    )
    assert not form.is_valid()
    assert "code" in form.errors


def test_recovery_form_password_boundaries_and_confirmation() -> None:
    for length, valid in ((14, False), (15, True), (128, True), (129, False)):
        password = "a" * length
        form = RecoveryForm(
            {"code": "00123456", "password": password, "confirm_password": password}
        )
        assert form.is_valid() is valid, (length, form.errors)

    mismatch = RecoveryForm(
        {"code": "00123456", "password": VALID_PASSWORD, "confirm_password": "другой пароль 2026"}
    )
    assert not mismatch.is_valid()
    assert "confirm_password" in mismatch.errors


def test_auth_form_never_echoes_passwords_or_code_after_error() -> None:
    form = RecoveryForm(
        {"code": "00123456", "password": "short", "confirm_password": "different-password-value"}
    )
    assert not form.is_valid()
    rendered = str(form)
    assert "00123456" not in rendered
    assert "short" not in rendered
    assert "different-password-value" not in rendered

    registration = RegistrationForm()
    password_html = str(
        registration["password"].field.widget.render(
            "password", "short-secret", attrs={"id": "id_password"}
        )
    )
    confirm_html = str(
        registration["confirm_password"].field.widget.render(
            "confirm_password", "other-secret", attrs={"id": "id_confirm_password"}
        )
    )
    assert '<input type="password"' in password_html
    assert "short-secret" not in password_html
    assert "other-secret" not in confirm_html
    assert VALID_REGISTRATION["username"]
