# ruff: noqa: RUF001
from __future__ import annotations

from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured, ValidationError

from accounts.passwords import (
    MAX_PASSWORD_LENGTH,
    MIN_COMMON_PASSWORDS,
    MIN_PASSWORD_LENGTH,
    LocalCommonPasswordValidator,
    PasswordLengthValidator,
    load_common_passwords,
    validate_password_policy,
)
from tests.feat01.helpers import (
    BLOCKED_COMMON_PASSWORD,
    password_validators,
    write_common_passwords,
)

pytestmark = pytest.mark.unit


def test_length_policy_boundaries_and_unicode_spaces() -> None:
    validator = PasswordLengthValidator()
    for good in ("a" * 15, "a" * 128, "пароль с пробелами 2026", "🔐" * 15):
        validator(good)
    for bad in ("a" * 14, "a" * 129, ""):
        with pytest.raises(ValidationError):
            validator(bad)
    assert MIN_PASSWORD_LENGTH == 15
    assert MAX_PASSWORD_LENGTH == 128


def test_local_common_list_missing_short_duplicate_or_out_of_range_fails_closed(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing.txt"
    with pytest.raises(ImproperlyConfigured):
        load_common_passwords(str(missing))
    with pytest.raises(ImproperlyConfigured):
        LocalCommonPasswordValidator(path=missing)("synthetic password value")

    short = tmp_path / "short.txt"
    short.write_text("\n".join(["a" * 20, "b" * 20]), encoding="utf-8")
    with pytest.raises(ImproperlyConfigured):
        load_common_passwords(str(short))

    duplicate = tmp_path / "duplicate.txt"
    values = [f"synthetic-common-fixture-{i:04d}" for i in range(MIN_COMMON_PASSWORDS - 1)]
    values.append(values[0])
    duplicate.write_text("\n".join(values), encoding="utf-8")
    with pytest.raises(ImproperlyConfigured):
        load_common_passwords(str(duplicate))

    wrong_length = tmp_path / "wrong-length.txt"
    values = [f"synthetic-common-fixture-{i:04d}" for i in range(MIN_COMMON_PASSWORDS)]
    values[0] = "too-short"
    wrong_length.write_text("\n".join(values), encoding="utf-8")
    with pytest.raises(ImproperlyConfigured):
        load_common_passwords(str(wrong_length))


def test_local_common_list_requires_at_least_3000_unique_values(tmp_path: Path) -> None:
    path = write_common_passwords(tmp_path / "common.txt", count=MIN_COMMON_PASSWORDS)
    common = load_common_passwords(str(path))
    assert len(common) >= 3000
    validator = LocalCommonPasswordValidator(path=path)
    validator("not in the list strong pass 2026")
    with pytest.raises(ValidationError):
        validator("synthetic-common-fixture-0001")
    with pytest.raises(ValidationError):
        validator(BLOCKED_COMMON_PASSWORD.upper())


def test_validate_password_policy_uses_length_and_local_common_validators(
    tmp_path: Path,
    settings: object,
) -> None:
    path = write_common_passwords(tmp_path / "common.txt")
    settings.AUTH_PASSWORD_VALIDATORS = password_validators(path)  # type: ignore[attr-defined]
    validate_password_policy("a" * 15)
    validate_password_policy("пароль с пробелами 2026")
    with pytest.raises(ValidationError):
        validate_password_policy("a" * 14)
    with pytest.raises(ValidationError):
        validate_password_policy("a" * 129)
    with pytest.raises(ValidationError):
        validate_password_policy(BLOCKED_COMMON_PASSWORD)
