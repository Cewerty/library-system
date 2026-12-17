from __future__ import annotations

from typing import Any

import pytest
from django.core.exceptions import ValidationError

from accounts.passwords import (
    MIN_COMMON_PASSWORDS,
    LocalCommonPasswordValidator,
    default_common_passwords_path,
    load_common_passwords,
    validate_password_policy,
)

pytestmark = pytest.mark.unit


def test_versioned_default_common_password_list_is_complete_and_used() -> None:
    path = default_common_passwords_path()
    values = load_common_passwords(str(path))
    assert len(values) >= MIN_COMMON_PASSWORDS
    assert len(values) == 10898
    assert all(15 <= len(value) <= 128 for value in values)
    assert len(set(values)) == len(values)

    validator = LocalCommonPasswordValidator()
    with pytest.raises(ValidationError):
        validator("123456789987654321")
    validator("уникальный надёжный пароль 2026")


def test_policy_uses_versioned_default_list_when_configured(settings: Any) -> None:
    settings.AUTH_PASSWORD_VALIDATORS = [
        {"NAME": "accounts.passwords.PasswordLengthValidator"},
        {"NAME": "accounts.passwords.LocalCommonPasswordValidator"},
    ]
    with pytest.raises(ValidationError):
        validate_password_policy("Mailcreated5240")
    validate_password_policy("уникальный надёжный пароль 2026")
