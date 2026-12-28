from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory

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
