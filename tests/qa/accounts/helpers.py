from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Any
from uuid import UUID

import jwt
import pytest
from django.conf import settings as django_settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.hashers import make_password
from django.test import Client

from accounts.models import User, UserRole
from accounts.rate_limit import RateLimitDecision
from audit.models import AuditEvent

CSRF_INPUT_RE = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')
QA_JWT_SECRET = "-".join(
    [
        "qa-feat01-jwt-secret-key",
        "0123456789abcdef",
        "0123456789abcdef",
        "0123456789abcdef",
    ]
)
QA_STRONG_PASSWORD = "qa-2026-strong!"
QA_REGISTRATION_PASSWORD = "qa-registration-password-2026"
QA_RECOVERY_PASSWORD = "qa-recovery-password-2026"
QA_MISMATCH_PASSWORD = "qa-mismatch-password-2026"

QA_REGISTRATION: dict[str, str] = {
    "username": "qa_new_reader",
    "last_name": "Petrov",
    "first_name": "Ivan",
    "faculty": "Engineering",
    "group": "QA-24-1",
    "password": QA_REGISTRATION_PASSWORD,
    "confirm_password": QA_REGISTRATION_PASSWORD,
}


class AlwaysAllowLimiter:
    """Deterministic limiter used only to isolate non-rate-limit QA scenarios."""

    def hit_login(self, *, ip: str, username: str) -> RateLimitDecision:
        del ip, username
        return RateLimitDecision(allowed=True)

    def hit_registration(self, *, ip: str) -> RateLimitDecision:
        del ip
        return RateLimitDecision(allowed=True)

    def hit_recovery(self, *, ip: str) -> RateLimitDecision:
        del ip
        return RateLimitDecision(allowed=True)


class QaFailingAuditRecorder:
    """Real-contract recorder that fails to prove transactional rollback."""

    def __init__(self, *, message: str = "qa audit failure") -> None:
        self.message = message
        self.calls = 0

    def record(
        self,
        *,
        actor: AbstractBaseUser | None,
        action: str,
        entity_type: str,
        entity_id: int,
        correlation_id: UUID,
        payload: Mapping[str, object],
        occurred_at: datetime | None = None,
    ) -> AuditEvent:
        del actor, action, entity_type, entity_id, correlation_id, payload, occurred_at
        self.calls += 1
        raise RuntimeError(self.message)


def configure_http_auth(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    limiter: Any | None = None,
) -> AlwaysAllowLimiter | Any:
    """Configure real production URL/CSRF/JWT settings with an auth limiter."""

    settings.ROOT_URLCONF = "config.urls"
    settings.JWT_SECRET_KEY = QA_JWT_SECRET
    settings.JWT_ISSUER = "library-system"
    settings.JWT_AUDIENCE = "library-api"
    settings.CSRF_COOKIE_NAME = "__Host-library_csrf"
    settings.CSRF_COOKIE_PATH = "/"
    settings.CSRF_COOKIE_SECURE = True
    settings.CSRF_COOKIE_SAMESITE = "Lax"
    settings.ACCOUNTS_TRUSTED_PROXY_IPS = []
    settings.AUTH_PASSWORD_VALIDATORS = [
        {"NAME": "accounts.passwords.PasswordLengthValidator"},
        {"NAME": "accounts.passwords.LocalCommonPasswordValidator"},
    ]
    chosen = limiter if limiter is not None else AlwaysAllowLimiter()
    monkeypatch.setattr("accounts.middleware.get_rate_limiter", lambda: chosen)
    return chosen


def secure_client(
    *,
    enforce_csrf_checks: bool = False,
    raise_request_exception: bool = True,
) -> Client:
    return Client(
        enforce_csrf_checks=enforce_csrf_checks,
        raise_request_exception=raise_request_exception,
        HTTP_REFERER="https://testserver/auth/login/",
    )


def csrf_token_from_html(html: str) -> str:
    match = CSRF_INPUT_RE.search(html)
    assert match is not None, "CSRF hidden input is missing"
    return match.group(1)


def fetch_csrf(client: Client, path: str = "/auth/login/") -> str:
    response = client.get(path, secure=True)
    assert response.status_code == 200, (path, response.status_code)
    return csrf_token_from_html(response.content.decode())


def registration_data(**overrides: str) -> dict[str, str]:
    data = dict(QA_REGISTRATION)
    data.update(overrides)
    return data


@lru_cache(maxsize=64)
def _cached_qa_password_hash(password: str, hashers: tuple[str, ...]) -> str:
    del hashers
    return make_password(password)


def make_qa_user(
    *,
    username: str,
    password: str = QA_STRONG_PASSWORD,
    role: str | None = "reader",
    is_active: bool = True,
    is_staff: bool = False,
    is_superuser: bool = False,
    auth_version: int = 0,
    email: str = "",
    patronymic: str = "",
    first_name: str = "Ivan",
    last_name: str = "Petrov",
    faculty: str = "Engineering",
    group: str = "QA-24-1",
) -> User:
    user = User(
        username=username,
        email=email,
        first_name=first_name,
        last_name=last_name,
        patronymic=patronymic,
        faculty=faculty,
        group=group,
        is_active=is_active,
        is_staff=is_staff,
        is_superuser=is_superuser,
        auth_version=auth_version,
        password=_cached_qa_password_hash(password, tuple(django_settings.PASSWORD_HASHERS)),
    )
    user.save()
    if role is not None:
        UserRole.objects.create(user=user, role=role)
    return user


def bearer_refresh_sid(refresh_token: str) -> str:
    raw = jwt.decode(  # pyright: ignore[reportUnknownMemberType]
        refresh_token,
        options={"verify_signature": False},
    )
    sid = raw.get("sid")
    assert isinstance(sid, str)
    return sid


def decode_token_claims(token: str, *, secret: str) -> dict[str, Any]:
    raw = jwt.decode(  # pyright: ignore[reportUnknownMemberType]
        token,
        secret,
        algorithms=["HS256"],
        audience="library-api",
        issuer="library-system",
        options={"verify_exp": False, "verify_iat": False},
    )
    assert isinstance(raw, dict)
    return {str(key): value for key, value in raw.items()}  # type: ignore[union-attr]


def recent_expired_access_token(
    *,
    secret: str,
    user: User,
    sid: str,
    now: datetime,
    auth_version: int | None = None,
) -> str:
    assert user.pk is not None
    payload: dict[str, object] = {
        "iss": "library-system",
        "aud": "library-api",
        "sub": str(user.pk),
        "iat": int((now - timedelta(minutes=10)).timestamp()),
        "exp": int((now - timedelta(minutes=5)).timestamp()),
        "type": "access",
        "sid": sid,
        "ver": user.auth_version if auth_version is None else auth_version,
    }
    encoded = jwt.encode(  # pyright: ignore[reportUnknownMemberType]
        payload, secret, algorithm="HS256"
    )
    return str(encoded)
