from __future__ import annotations

import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from django.contrib import admin as django_admin
from django.test import Client
from django.urls import clear_url_caches

from accounts.admin_site import (
    ADMIN_SESSION_AGE_SECONDS,
    ADMIN_SESSION_COOKIE_NAME,
    ADMIN_SESSION_COOKIE_PATH,
    ProtectedAdminSite,
    resolve_admin_staff_user,
)
from accounts.models import User
from accounts.rate_limit import FakeRateLimiter
from accounts.services import DjangoUserAccessService
from tests.factories import make_user
from tests.feat01.helpers import (
    VALID_PASSWORD,
    configure_auth_settings,
    extract_csrf,
    fetch_csrf,
    secure_client,
)


@dataclass
class StaffHarness:
    limiter: FakeRateLimiter
    common_path: Path
    urls_module: str = "tests.feat04.staff_urls"


def install_protected_site(monkeypatch: pytest.MonkeyPatch) -> None:
    site = django_admin.site
    if isinstance(site, ProtectedAdminSite):
        cast(Any, site).install_protected_defaults()
        return
    monkeypatch.setattr(site, "__class__", ProtectedAdminSite)
    cast(Any, site).install_protected_defaults()


def configure_staff_settings(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    limiter: FakeRateLimiter | None = None,
    root_urlconf: str = "tests.feat04.staff_urls",
) -> StaffHarness:
    harness = configure_auth_settings(
        settings,
        monkeypatch,
        tmp_path,
        limiter=limiter,
        root_urlconf=root_urlconf,
    )
    settings.SESSION_COOKIE_NAME = ADMIN_SESSION_COOKIE_NAME
    settings.SESSION_COOKIE_PATH = ADMIN_SESSION_COOKIE_PATH
    settings.SESSION_COOKIE_HTTPONLY = True
    settings.SESSION_COOKIE_SECURE = True
    settings.SESSION_COOKIE_SAMESITE = "Lax"
    settings.SESSION_COOKIE_AGE = ADMIN_SESSION_AGE_SECONDS
    settings.SESSION_SAVE_EVERY_REQUEST = False
    settings.ADMIN_SESSION_AGE_SECONDS = ADMIN_SESSION_AGE_SECONDS
    settings.SESSION_COOKIE_DOMAIN = None
    return StaffHarness(limiter=harness.limiter, common_path=harness.common_path)


def setup_staff_env(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    limiter: FakeRateLimiter | None = None,
    root_urlconf: str = "tests.feat04.staff_urls",
) -> StaffHarness:
    harness = configure_staff_settings(
        settings,
        monkeypatch,
        tmp_path,
        limiter=limiter,
        root_urlconf=root_urlconf,
    )
    install_protected_site(monkeypatch)
    sys.modules.pop(root_urlconf, None)
    clear_url_caches()
    return harness


@pytest.fixture(name="staff_env")
def staff_env(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Iterator[StaffHarness]:
    harness = setup_staff_env(settings, monkeypatch, tmp_path)
    yield harness
    sys.modules.pop(harness.urls_module, None)
    clear_url_caches()


def make_admin(username: str = "staff_admin", *, password: str = VALID_PASSWORD) -> User:
    user = make_user(username=username, role="admin", is_staff=True, password=password)
    # Sync Django infrastructure permissions from UserRole; same-role call is
    # an idempotent drift cleanup without an extra roles_changed event.
    DjangoUserAccessService().assign_role(
        user,
        int(user.pk),
        "admin",
        correlation_id=uuid4(),
    )
    user.refresh_from_db()
    return user


def make_librarian(
    actor: User,
    username: str = "staff_librarian",
    *,
    password: str = VALID_PASSWORD,
) -> User:
    user = make_user(username=username, role=None, is_staff=False, password=password)
    DjangoUserAccessService().assign_role(
        actor,
        int(user.pk),
        "librarian",
        correlation_id=uuid4(),
    )
    user.refresh_from_db()
    return user


def login_admin(
    client: Client,
    *,
    username: str,
    password: str = VALID_PASSWORD,
    next_url: str | None = None,
    secure: bool = True,
) -> Any:
    token = fetch_csrf(client, "/admin/login/")
    data: dict[str, str] = {
        "username": username,
        "password": password,
        "csrfmiddlewaretoken": token,
    }
    if next_url is not None:
        data["next"] = next_url
    return client.post("/admin/login/", data, secure=secure)


def admin_csrf(client: Client, path: str = "/admin/") -> str:
    response = client.get(path, secure=True)
    assert response.status_code == 200
    return extract_csrf(response.content.decode())


__all__ = [
    "StaffHarness",
    "admin_csrf",
    "configure_staff_settings",
    "extract_csrf",
    "install_protected_site",
    "login_admin",
    "make_admin",
    "make_librarian",
    "resolve_admin_staff_user",
    "secure_client",
    "setup_staff_env",
    "staff_env",
]
