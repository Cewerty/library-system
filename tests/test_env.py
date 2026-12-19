from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from pydantic import ValidationError

from config.env import Settings

pytestmark = pytest.mark.unit

ENV_KEYS = (
    "DJANGO_DEBUG",
    "DJANGO_SECRET_KEY",
    "DJANGO_ALLOWED_HOSTS",
    "DJANGO_CSRF_TRUSTED_ORIGINS",
    "DJANGO_TIME_ZONE",
    "JWT_SECRET_KEY",
    "TRUSTED_PROXY_IPS",
    "TRUSTED_PROXY_CIDRS",
    "APP_ENVIRONMENT",
    "APP_RELEASE_SHA",
    "POSTGRES_DB",
    "POSTGRES_TEST_DB",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_TEST_USER",
    "POSTGRES_TEST_PASSWORD",
    "POSTGRES_CONNECT_TIMEOUT",
    "VALKEY_URL",
    "LOG_LEVEL",
)

BASE_VALUES: dict[str, Any] = {
    "django_secret_key": "test-only-secret-key-that-is-long-enough-for-validation-1234567890",
    "jwt_secret_key": "test-only-jwt-secret-key-that-is-long-enough-0123456789",
    "django_allowed_hosts": "localhost,127.0.0.1",
    "django_csrf_trusted_origins": "http://localhost:8000",
    "postgres_db": "library_dev",
    "postgres_user": "library",
    "postgres_password": "test-only-password",
    "postgres_test_db": "library_test",
    "postgres_test_user": "library_test",
    "postgres_test_password": "test-only-password",
    "postgres_host": "127.0.0.1",
    "postgres_port": 15432,
    "valkey_url": "redis://127.0.0.1:16379/0",
}


@pytest.fixture(autouse=True)
def _clean_settings_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    yield


def make_settings(**overrides: Any) -> Settings:
    values = {**BASE_VALUES, **overrides}
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def test_valid_settings_parse_csv_and_defaults() -> None:
    settings = make_settings()

    assert settings.django_allowed_hosts == ["localhost", "127.0.0.1"]
    assert settings.django_csrf_trusted_origins == ["http://localhost:8000"]
    assert settings.django_time_zone == "Asia/Yekaterinburg"
    assert settings.postgres_test_db == "library_test"
    assert settings.postgres_test_user == "library_test"
    assert settings.postgres_test_password is not None
    assert settings.log_level == "INFO"
    assert settings.trusted_proxy_ips == []
    assert settings.trusted_proxy_cidrs == []
    assert settings.app_environment == "development"
    assert settings.app_release_sha == "dev"
    assert "test-only-secret-key" not in str(settings.django_secret_key)
    assert "test-only-jwt-secret-key" not in str(settings.jwt_secret_key)


def test_missing_required_values_fail_fast() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,  # pyright: ignore[reportCallIssue]
            django_allowed_hosts="localhost",
        )


def test_short_secret_fails_fast() -> None:
    with pytest.raises(ValidationError):
        make_settings(django_secret_key="too-short")


def test_short_jwt_secret_fails_fast() -> None:
    with pytest.raises(ValidationError):
        make_settings(jwt_secret_key="too-short")


def test_trusted_proxy_ips_parse_csv() -> None:
    settings = make_settings(trusted_proxy_ips="127.0.0.1, 10.0.0.2")
    assert settings.trusted_proxy_ips == ["127.0.0.1", "10.0.0.2"]


def test_invalid_port_fails_fast() -> None:
    with pytest.raises(ValidationError):
        make_settings(postgres_port=70000)


def test_invalid_time_zone_fails_fast() -> None:
    with pytest.raises(ValidationError):
        make_settings(django_time_zone="Not/AZone")


def test_invalid_valkey_url_fails_fast() -> None:
    with pytest.raises(ValidationError):
        make_settings(valkey_url="http://127.0.0.1:16379/0")


def test_log_level_is_normalized() -> None:
    settings = make_settings(log_level="debug")
    assert settings.log_level == "DEBUG"


def test_trusted_proxy_cidrs_parse_and_validate() -> None:
    settings = make_settings(trusted_proxy_cidrs="172.30.41.0/24, 10.0.0.2/32")
    assert settings.trusted_proxy_cidrs == ["172.30.41.0/24", "10.0.0.2/32"]
    with pytest.raises(ValidationError):
        make_settings(trusted_proxy_cidrs="not-a-cidr")


def test_logging_environment_and_release_fields() -> None:
    settings = make_settings(app_environment="production", app_release_sha="4bc2dd4")
    assert settings.app_environment == "production"
    assert settings.app_release_sha == "4bc2dd4"
