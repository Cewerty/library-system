from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from django.conf import settings
from django.contrib.auth.password_validation import (
    CommonPasswordValidator,
    get_password_validators,
    validate_password,
)
from django.core.exceptions import ImproperlyConfigured, ValidationError

MIN_PASSWORD_LENGTH = 15
MAX_PASSWORD_LENGTH = 128
MIN_COMMON_PASSWORDS = 3000

LENGTH_MESSAGE = (
    "Пароль должен содержать от 15 до 128 символов. Пробелы и Unicode допустимы; "
    "ограничений на состав символов нет."
)
COMMON_MESSAGE = "Этот пароль слишком распространён. Выберите другой."


def default_common_passwords_path() -> Path:
    return Path(__file__).resolve().parent / "data" / "common-passwords-v1.txt"


def configured_common_passwords_path() -> Path:
    configured = getattr(settings, "ACCOUNTS_COMMON_PASSWORDS_FILE", None)
    if configured:
        return Path(str(configured))
    return default_common_passwords_path()


@lru_cache(maxsize=8)
def load_common_passwords(path_value: str) -> frozenset[str]:
    """Load the versioned local list; fail closed when missing or too small.

    The list file is one password per line in UTF-8. It must contain at least
    3000 unique values, every value within the accepted 15..128 character
    length. Values are compared case-insensitively, matching Django's
    CommonPasswordValidator behavior.
    """

    path = Path(path_value)
    if not path.is_file():
        raise ImproperlyConfigured(
            "Local common-password list is missing; an owner-approved versioned list "
            f"is required at {path}."
        )
    values: set[str] = set()
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        value = raw_line.rstrip("\r\n")
        if value == "":
            continue
        if not (MIN_PASSWORD_LENGTH <= len(value) <= MAX_PASSWORD_LENGTH):
            raise ImproperlyConfigured(
                "Local common-password list contains a value outside 15..128 characters."
            )
        lowered = value.lower()
        if lowered in values:
            raise ImproperlyConfigured("Local common-password list must contain unique values.")
        values.add(lowered)
    if len(values) < MIN_COMMON_PASSWORDS:
        raise ImproperlyConfigured(
            "Local common-password list must contain at least 3000 unique values; "
            f"found {len(values)}."
        )
    return frozenset(values)


class PasswordLengthValidator:
    """ADR-0014 length policy: 15..128 characters inclusive, spaces and Unicode allowed."""

    def validate(self, password: str, user: Any = None) -> None:
        del user
        length = len(password)
        if length < MIN_PASSWORD_LENGTH or length > MAX_PASSWORD_LENGTH:
            raise ValidationError(LENGTH_MESSAGE, code="password_length")

    def __call__(self, password: str, user: Any = None) -> None:
        self.validate(password, user)

    def get_help_text(self) -> str:
        return LENGTH_MESSAGE


class LocalCommonPasswordValidator(CommonPasswordValidator):
    """Django CommonPasswordValidator backed by the versioned local list."""

    def __init__(self, path: str | Path | None = None) -> None:
        # Fail-closed validation and loading happen in validate()/__call__.
        self._path = Path(path) if path is not None else None
        self.passwords: set[str] = set()

    def _resolved_path(self) -> Path:
        return self._path if self._path is not None else configured_common_passwords_path()

    def validate(self, password: str, user: Any = None) -> None:
        del user
        common = load_common_passwords(str(self._resolved_path()))
        if password.lower() in common:
            raise ValidationError(COMMON_MESSAGE, code="password_too_common")

    def __call__(self, password: str, user: Any = None) -> None:
        self.validate(password, user)

    def get_help_text(self) -> str:
        return COMMON_MESSAGE


def validate_password_policy(password: str, user: Any = None) -> None:
    """Apply the single server-side ADR-0014 policy before any password write."""

    PasswordLengthValidator().validate(password)
    configured = get_password_validators(settings.AUTH_PASSWORD_VALIDATORS)
    validate_password(password, user=user, password_validators=configured)
