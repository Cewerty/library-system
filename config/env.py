from __future__ import annotations

from functools import lru_cache
from ipaddress import ip_network
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Typed runtime configuration. Invalid or missing values fail fast (NFR-CFG-01)."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    django_debug: bool = False
    django_secret_key: SecretStr = Field(min_length=50)
    django_allowed_hosts: Annotated[list[str], NoDecode] = Field(min_length=1)
    django_csrf_trusted_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    django_time_zone: str = "Asia/Yekaterinburg"
    jwt_secret_key: SecretStr = Field(min_length=32)
    trusted_proxy_ips: Annotated[list[str], NoDecode] = Field(default_factory=list)

    postgres_db: str = Field(min_length=1)
    postgres_user: str = Field(min_length=1)
    postgres_password: SecretStr = Field(min_length=1)
    postgres_host: str = Field(default="postgres", min_length=1)
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_connect_timeout: int = Field(default=3, ge=1, le=30)

    # Test database uses separate credentials and a separate database name.
    postgres_test_db: str = Field(default="library_test", min_length=1)
    postgres_test_user: str | None = Field(default=None, min_length=1)
    postgres_test_password: SecretStr | None = Field(default=None, min_length=1)

    valkey_url: str = Field(min_length=1)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    app_environment: str = Field(default="development", min_length=1)
    app_release_sha: str = Field(default="dev", min_length=1)

    # Trusted reverse-proxy CIDRs (Caddy backend network). Empty in dev/tests;
    # production settings fail fast when empty and login/registration fail
    # closed when a request peer is not in this list (ADR-0006/ADR-0010).
    trusted_proxy_cidrs: Annotated[list[str], NoDecode] = Field(default_factory=list)

    @field_validator(
        "django_allowed_hosts",
        "django_csrf_trusted_origins",
        "trusted_proxy_ips",
        "trusted_proxy_cidrs",
        mode="before",
    )
    @classmethod
    def _split_csv(cls, value: str | list[str]) -> list[str]:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("django_time_zone")
    @classmethod
    def _validate_time_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown IANA time zone: {value}") from exc
        return value

    @field_validator("valkey_url")
    @classmethod
    def _validate_valkey_url(cls, value: str) -> str:
        if not value.startswith(("redis://", "rediss://")):
            raise ValueError("VALKEY_URL must start with redis:// or rediss://")
        return value

    @field_validator("trusted_proxy_cidrs")
    @classmethod
    def _validate_trusted_proxy_cidrs(cls, value: list[str]) -> list[str]:
        for item in value:
            try:
                ip_network(item, strict=False)
            except ValueError as exc:
                raise ValueError(f"invalid trusted proxy CIDR: {item}") from exc
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        if isinstance(value, str):
            return value.upper()
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # pyright: ignore[reportCallIssue]  # pydantic-settings loads fields from env
