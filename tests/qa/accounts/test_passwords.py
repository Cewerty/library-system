from __future__ import annotations

import socket
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import pytest
from django.contrib.auth.hashers import Argon2PasswordHasher, identify_hasher
from django.core.exceptions import ValidationError

from accounts.models import RecoveryCode, User, UserRole
from accounts.passwords import (
    default_common_passwords_path,
    load_common_passwords,
    validate_password_policy,
)
from accounts.services import issue_recovery_code
from tests.qa.accounts.helpers import (
    QA_STRONG_PASSWORD,
    configure_http_auth,
    make_qa_user,
    registration_data,
    secure_client,
)

pytestmark = pytest.mark.integration

COMMON_PASSWORD_FROM_LOCAL_LIST = "123456789987654321"
BOUNDARY_BASE = "qa-boundary-15!"


@dataclass(frozen=True, slots=True)
class PasswordAttempt:
    response: Any
    username: str
    user: User | None
    initial_password_hash: str | None
    recovery_code: RecoveryCode | None


class PasswordPathHarness:
    """Drives the two active ADR-0014 password paths: registration and recovery."""

    def __init__(
        self,
        path_kind: str,
        settings: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert path_kind in {"registration", "recovery"}
        configure_http_auth(settings, monkeypatch)
        self.path_kind = path_kind
        self.client = secure_client()
        self.librarian: User | None = None
        if path_kind == "recovery":
            self.librarian = make_qa_user(
                username=f"qa_password_librarian_{uuid4().hex[:8]}",
                password=QA_STRONG_PASSWORD,
                role=UserRole.Role.LIBRARIAN,
            )

    def attempt(
        self,
        password: str,
        *,
        confirm_password: str | None = None,
    ) -> PasswordAttempt:
        suffix = uuid4().hex[:12]
        confirmation = password if confirm_password is None else confirm_password
        if self.path_kind == "registration":
            username = f"qa_reg_password_{suffix}"
            response = self.client.post(
                "/auth/register/",
                registration_data(
                    username=username,
                    password=password,
                    confirm_password=confirmation,
                ),
                secure=True,
            )
            created = User.objects.filter(username=username).first()
            return PasswordAttempt(
                response=response,
                username=username,
                user=created,
                initial_password_hash=None,
                recovery_code=None,
            )

        assert self.librarian is not None
        username = f"qa_rec_password_{suffix}"
        reader = make_qa_user(username=username, password=QA_STRONG_PASSWORD)
        initial_hash = reader.password
        issued = issue_recovery_code(self.librarian, int(reader.pk))
        response = self.client.post(
            "/auth/recovery/",
            {
                "code": issued.code,
                "password": password,
                "confirm_password": confirmation,
            },
            secure=True,
        )
        reader.refresh_from_db()
        issued.recovery_code.refresh_from_db()
        return PasswordAttempt(
            response=response,
            username=username,
            user=reader,
            initial_password_hash=initial_hash,
            recovery_code=issued.recovery_code,
        )


@pytest.mark.django_db
@pytest.mark.parametrize("path_kind", ["registration", "recovery"])
@pytest.mark.parametrize(
    ("length", "accepted"),
    [
        pytest.param(14, False, id="14-rejected"),
        pytest.param(15, True, id="15-accepted"),
        pytest.param(128, True, id="128-accepted"),
        pytest.param(129, False, id="129-rejected"),
    ],
)
def test_password_length_boundaries_on_active_paths(
    path_kind: str,
    length: int,
    accepted: bool,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = PasswordPathHarness(path_kind, settings, monkeypatch)
    if length <= len(BOUNDARY_BASE):
        password = BOUNDARY_BASE[:length]
    else:
        password = BOUNDARY_BASE + "x" * (length - len(BOUNDARY_BASE))
    assert len(password) == length

    result = harness.attempt(password)

    if accepted:
        assert result.response.status_code == 302
        assert result.user is not None
        assert result.user.check_password(password)
        assert "argon2id" in result.user.password
        assert isinstance(identify_hasher(result.user.password), Argon2PasswordHasher)
        if path_kind == "registration":
            assert result.recovery_code is None
            assert UserRole.objects.get(user=result.user).role == UserRole.Role.READER
        else:
            assert result.recovery_code is not None
            assert result.recovery_code.consumed_at is not None
            assert result.user.auth_version == 1
            assert not result.user.check_password(QA_STRONG_PASSWORD)
    else:
        assert result.response.status_code == 200
        assert password not in result.response.content.decode()
        if path_kind == "registration":
            assert result.user is None
            assert not User.objects.filter(username=result.username).exists()
        else:
            assert result.user is not None
            assert result.initial_password_hash is not None
            assert result.user.password == result.initial_password_hash
            assert result.recovery_code is not None
            assert result.recovery_code.consumed_at is None
            assert result.recovery_code.invalidated_at is None
            assert result.user.auth_version == 0


@pytest.mark.django_db
@pytest.mark.parametrize("path_kind", ["registration", "recovery"])
def test_password_unicode_spaces_preserved_and_argon2id_on_active_paths(
    path_kind: str,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = PasswordPathHarness(path_kind, settings, monkeypatch)
    password = f"  Книга  2026 🔐 {uuid4().hex[:8]}  "
    assert len(password) >= 15
    assert password != password.strip()
    assert "  " in password.strip()

    result = harness.attempt(password)

    assert result.response.status_code == 302
    assert result.user is not None
    assert result.user.check_password(password)
    assert not result.user.check_password(password.strip())
    assert "argon2id" in result.user.password
    assert isinstance(identify_hasher(result.user.password), Argon2PasswordHasher)
    assert settings.PASSWORD_HASHERS[0] == "django.contrib.auth.hashers.Argon2PasswordHasher"
    if path_kind == "recovery":
        assert result.recovery_code is not None
        assert result.recovery_code.consumed_at is not None


@pytest.mark.django_db
@pytest.mark.parametrize("path_kind", ["registration", "recovery"])
def test_local_common_password_dictionary_rejects_on_active_paths(
    path_kind: str,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = PasswordPathHarness(path_kind, settings, monkeypatch)
    result = harness.attempt(COMMON_PASSWORD_FROM_LOCAL_LIST.upper())

    assert result.response.status_code == 200
    assert COMMON_PASSWORD_FROM_LOCAL_LIST.upper() not in result.response.content.decode()
    if path_kind == "registration":
        assert result.user is None
        assert not User.objects.filter(username=result.username).exists()
    else:
        assert result.user is not None
        assert result.initial_password_hash is not None
        assert result.user.password == result.initial_password_hash
        assert result.recovery_code is not None
        assert result.recovery_code.consumed_at is None
        assert result.recovery_code.invalidated_at is None
        assert result.user.auth_version == 0


def test_default_common_password_dictionary_is_local_large_and_offline(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = default_common_passwords_path()
    assert path.is_file()
    raw_values = [line for line in path.read_text(encoding="utf-8").splitlines() if line != ""]
    assert len(raw_values) >= 3000
    assert len({value.lower() for value in raw_values}) >= 3000

    loaded = load_common_passwords(str(path))
    assert len(loaded) >= 3000
    assert COMMON_PASSWORD_FROM_LOCAL_LIST in loaded
    assert QA_STRONG_PASSWORD.lower() not in loaded

    settings.AUTH_PASSWORD_VALIDATORS = [
        {"NAME": "accounts.passwords.PasswordLengthValidator"},
        {"NAME": "accounts.passwords.LocalCommonPasswordValidator"},
    ]
    settings.PASSWORD_HASHERS = [
        "django.contrib.auth.hashers.Argon2PasswordHasher",
    ]

    def forbidden_network(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise AssertionError("password policy must not perform network calls")

    monkeypatch.setattr(socket.socket, "connect", forbidden_network)
    monkeypatch.setattr(socket, "create_connection", forbidden_network)
    with pytest.raises(ValidationError):
        validate_password_policy(COMMON_PASSWORD_FROM_LOCAL_LIST)
    with pytest.raises(ValidationError):
        validate_password_policy(COMMON_PASSWORD_FROM_LOCAL_LIST.upper())
    validate_password_policy(QA_STRONG_PASSWORD)
