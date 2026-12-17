from __future__ import annotations

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from django.http import HttpResponse
from django.utils import timezone

from accounts.contracts import TokenPair
from accounts.cookies import (
    ACCESS_COOKIE_NAME,
    ACCESS_COOKIE_PATH,
    REFRESH_COOKIE_NAME,
    REFRESH_COOKIE_PATH,
    clear_auth_cookies,
    set_auth_cookies,
)

pytestmark = pytest.mark.unit


def _pair(now: datetime) -> TokenPair:
    return TokenPair(
        access_token="access-token-value",
        refresh_token="refresh-token-value",
        access_expires_at=now + timedelta(minutes=5),
        refresh_expires_at=now + timedelta(minutes=30),
        absolute_expires_at=now + timedelta(hours=8),
        session_id=uuid4(),
    )


def test_set_auth_cookies_flags_paths_host_only_and_expiry() -> None:
    now = timezone.now()
    response = HttpResponse()
    set_auth_cookies(response, _pair(now), now=now)

    access = response.cookies[ACCESS_COOKIE_NAME]
    refresh = response.cookies[REFRESH_COOKIE_NAME]
    assert access.value == "access-token-value"
    assert refresh.value == "refresh-token-value"
    assert access["path"] == ACCESS_COOKIE_PATH == "/"
    assert refresh["path"] == REFRESH_COOKIE_PATH == "/auth/session/"
    for morsel in (access, refresh):
        assert morsel["httponly"] is True
        assert morsel["secure"] is True
        assert morsel["samesite"] == "Lax"
        assert not morsel["domain"]
        assert morsel["expires"]
    assert 295 <= int(access["max-age"]) <= 305
    assert 1795 <= int(refresh["max-age"]) <= 1805


def test_clear_auth_cookies_deletes_both_original_paths_securely() -> None:
    response = HttpResponse()
    clear_auth_cookies(response)

    access = response.cookies[ACCESS_COOKIE_NAME]
    refresh = response.cookies[REFRESH_COOKIE_NAME]
    assert access["path"] == ACCESS_COOKIE_PATH
    assert refresh["path"] == REFRESH_COOKIE_PATH
    assert access.value == ""
    assert refresh.value == ""
    for morsel in (access, refresh):
        assert morsel["max-age"] == 0
        assert morsel["expires"]
        assert morsel["secure"] is True
        assert morsel["httponly"] is True
        assert morsel["samesite"] == "Lax"
        assert not morsel["domain"]
