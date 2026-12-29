from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.test import RequestFactory

from accounts.access import landing_url_for_user
from accounts.cookies import ACCESS_COOKIE_NAME
from web.context_processors import jwt_navigation


def test_jwt_navigation_skips_admin_and_anonymous_without_cookie() -> None:
    rf = RequestFactory()

    admin_req = rf.get("/admin/")
    admin_req.COOKIES[ACCESS_COOKIE_NAME] = "dummy"
    assert jwt_navigation(admin_req) == {}

    anon_req = rf.get("/catalog/")
    assert jwt_navigation(anon_req) == {}


def test_jwt_navigation_exposes_reader_role_and_username_from_jwt() -> None:
    rf = RequestFactory()
    req = rf.get("/catalog/")
    req.COOKIES[ACCESS_COOKIE_NAME] = "valid-token"
    fake_user = SimpleNamespace(pk=7, username="alice_reader")

    with (
        patch("web.context_processors.get_request_jwt_user", return_value=fake_user),
        patch("web.context_processors.get_user_role", return_value="reader"),
    ):
        ctx = jwt_navigation(req)

    assert ctx == {"ui_role": "reader", "ui_username": "alice_reader"}


@pytest.mark.parametrize("role", ["reader", "librarian", "admin", None])
def test_landing_url_for_user_opens_account_for_all_jwt_roles(role: str | None) -> None:
    fake_user = SimpleNamespace(pk=11, username="staff_user")
    with patch("accounts.access.get_user_role", return_value=role):
        assert landing_url_for_user(fake_user) == "/account/"  # type: ignore[arg-type]
