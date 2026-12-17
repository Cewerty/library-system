from __future__ import annotations

from typing import Any

import pytest
from django.urls import reverse

from accounts.cookies import ACCESS_COOKIE_NAME
from tests.factories import make_loan, make_user
from tests.feat01.helpers import (
    VALID_PASSWORD,
    configure_auth_settings,
    fetch_csrf,
    secure_client,
)


@pytest.mark.unit
@pytest.mark.urls("tests.feat01.urls_test")
def test_auth_and_account_routes_use_nested_web_namespaces() -> None:
    assert reverse("web:accounts:login") == "/auth/login/"
    assert reverse("web:accounts:register") == "/auth/register/"
    assert reverse("web:accounts:recovery") == "/auth/recovery/"
    assert reverse("web:account:dashboard") == "/account/"
    assert reverse("web:account:loans") == "/account/loans/"


@pytest.mark.django_db
def test_cabinet_is_no_store_and_disables_htmx_history_cache(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="ui_reader", role="reader", password=VALID_PASSWORD)
    make_loan(reader=reader)
    client = secure_client()
    csrf = fetch_csrf(client, "/auth/login/")
    login = client.post(
        "/auth/login/",
        {"username": "ui_reader", "password": VALID_PASSWORD, "csrfmiddlewaretoken": csrf},
        secure=True,
    )
    assert login.status_code == 302
    assert login.cookies[ACCESS_COOKIE_NAME]

    full = client.get("/account/", secure=True)
    assert full.status_code == 200
    assert full["Cache-Control"] == "no-store"
    html = full.content.decode()
    assert 'hx-history="false"' in html
    assert 'hx-get="/account/loans/"' in html

    partial = client.get("/account/loans/", secure=True, HTTP_HX_REQUEST="true")
    assert partial.status_code == 200
    assert partial["Cache-Control"] == "no-store"
    assert "HX-Request" in partial["Vary"]
    partial_html = partial.content.decode()
    assert 'hx-push-url="false"' in partial_html
    assert 'hx-get="/account/loans/"' in partial_html
