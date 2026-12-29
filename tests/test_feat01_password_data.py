from __future__ import annotations

import hashlib
from typing import Any

import pytest
from django.contrib.auth.password_validation import CommonPasswordValidator
from django.core.exceptions import ValidationError

from accounts.passwords import (
    MIN_COMMON_PASSWORDS,
    LocalCommonPasswordValidator,
    default_common_passwords_path,
    load_common_passwords,
    validate_password_policy,
)

pytestmark = pytest.mark.unit

EXPECTED_LIST_SHA256 = "9b6c2d6913d862af5af2a1a2160f42eccd7f35423af249802ad01da620b2eef8"


def test_versioned_default_common_password_list_is_complete_and_used() -> None:
    path = default_common_passwords_path()
    canonical = path.read_text(encoding="utf-8").replace("\r\n", "\n").encode("utf-8")
    assert hashlib.sha256(canonical).hexdigest() == EXPECTED_LIST_SHA256
    values = load_common_passwords(str(path))
    assert len(values) == MIN_COMMON_PASSWORDS == 3000
    assert all(15 <= len(value) <= 128 for value in values)

    validator = LocalCommonPasswordValidator()
    assert isinstance(validator, CommonPasswordValidator)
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
