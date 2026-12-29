from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from django.test import Client

from accounts.rate_limit import FakeRateLimiter, RateLimitConfig

CSRF_INPUT_RE = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')
VALID_PASSWORD = "новый пароль 2026"
BLOCKED_COMMON_PASSWORD = "passwordpassword123"
JWT_TEST_SECRET = "feat01-unit-test-jwt-secret-key-0123456789abcdef"

VALID_REGISTRATION = {
    "username": "new_reader",
    "last_name": "Соколова",
    "first_name": "Анна",
    "patronymic": "Ивановна",
    "faculty": "Прикладная математика",
    "group": "ПМ-24-1",
    "password": VALID_PASSWORD,
    "confirm_password": VALID_PASSWORD,
}


def write_common_passwords(
    path: Path,
    *,
    count: int = 3000,
    extra: tuple[str, ...] = (BLOCKED_COMMON_PASSWORD, "qwertyuiopasdfghjkl"),
) -> Path:
    """Write a synthetic test-only list file with the required unique count."""

    values: list[str] = []
    seen: set[str] = set()
    for value in extra:
        lowered = value.lower()
        if lowered not in seen:
            seen.add(lowered)
            values.append(value)
    index = 0
    while len(values) < count:
        candidate = f"synthetic-common-fixture-{index:04d}"
        index += 1
        lowered = candidate.lower()
        if lowered not in seen:
            seen.add(lowered)
            values.append(candidate)
    path.write_text("\n".join(values) + "\n", encoding="utf-8")
    return path


def password_validators(common_path: Path) -> list[dict[str, Any]]:
    return [
        {"NAME": "accounts.passwords.PasswordLengthValidator"},
        {
            "NAME": "accounts.passwords.LocalCommonPasswordValidator",
            "OPTIONS": {"path": str(common_path)},
        },
    ]


def extract_csrf(html: str) -> str:
    match = CSRF_INPUT_RE.search(html)
    assert match is not None, "CSRF hidden input is missing"
    return match.group(1)


def oversized_rate_limit_config() -> RateLimitConfig:
    return RateLimitConfig(
        login_pair_limit=1000,
        login_pair_window_seconds=900,
        login_ip_limit=1000,
        login_ip_window_seconds=900,
        login_username_limit=1000,
        login_username_window_seconds=900,
        registration_ip_limit=1000,
        registration_ip_window_seconds=3600,
    )


@dataclass
class AuthHarness:
    limiter: FakeRateLimiter
    common_path: Path


def configure_auth_settings(
    settings: Any,
    monkeypatch: Any,
    tmp_path: Path,
    *,
    limiter: FakeRateLimiter | None = None,
    root_urlconf: str = "tests.feat01.urls_test",
) -> AuthHarness:
    common_path = write_common_passwords(tmp_path / "common-passwords.txt")
    fake = limiter or FakeRateLimiter(oversized_rate_limit_config())
    settings.ROOT_URLCONF = root_urlconf
    settings.JWT_SECRET_KEY = JWT_TEST_SECRET
    settings.JWT_ISSUER = "library-system"
    settings.JWT_AUDIENCE = "library-api"
    settings.AUTH_PASSWORD_VALIDATORS = password_validators(common_path)
    settings.MIDDLEWARE = [
        "django.middleware.security.SecurityMiddleware",
        "django.contrib.sessions.middleware.SessionMiddleware",
        "django.middleware.common.CommonMiddleware",
        "accounts.middleware.AuthAttemptRateLimitMiddleware",
        "django.middleware.csrf.CsrfViewMiddleware",
        "django.contrib.auth.middleware.AuthenticationMiddleware",
        "django.contrib.messages.middleware.MessageMiddleware",
        "django.middleware.clickjacking.XFrameOptionsMiddleware",
        "django_htmx.middleware.HtmxMiddleware",
    ]
    settings.CSRF_COOKIE_NAME = "__Host-library_csrf"
    settings.CSRF_COOKIE_SECURE = True
    settings.CSRF_COOKIE_PATH = "/"
    settings.CSRF_COOKIE_SAMESITE = "Lax"
    settings.ACCOUNTS_TRUSTED_PROXY_IPS = []
    monkeypatch.setattr("accounts.middleware.get_rate_limiter", lambda: fake)
    return AuthHarness(limiter=fake, common_path=common_path)


def secure_client(*, enforce_csrf_checks: bool = False) -> Client:
    # Browsers send Referer on HTTPS form posts; Django's CSRF referer check
    # applies to secure requests when checks are enforced.
    return Client(
        enforce_csrf_checks=enforce_csrf_checks,
        HTTP_REFERER="https://testserver/auth/login/",
    )


def fetch_csrf(client: Client, path: str = "/auth/login/") -> str:
    response = client.get(path, secure=True)
    assert response.status_code == 200
    html = response.content.decode()
    return extract_csrf(html)


def jwt_claims_expired_token(secret: str, *, user_id: int, sid: str, ver: int) -> str:
    import jwt

    now = int(datetime.now().timestamp())
    payload = {
        "iss": "library-system",
        "aud": "library-api",
        "sub": str(user_id),
        "iat": now - 600,
        "exp": now - 300,
        "type": "access",
        "sid": sid,
        "ver": ver,
    }
    token = jwt.encode(  # pyright: ignore[reportUnknownMemberType]
        payload, secret, algorithm="HS256"
    )
    return str(token)
