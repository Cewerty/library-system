from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.http import HttpRequest
from django.template.loader import render_to_string
from django.test import Client, RequestFactory
from django.utils.encoding import force_str

from web import views

pytestmark = pytest.mark.unit

CSRF_PATTERN = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')


def _valid_reference_data(**overrides: str) -> dict[str, str]:
    data = {
        "username": "new_reader",
        "last_name": "Соколова",
        "first_name": "Анна",
        "patronymic": "Ивановна",
        "faculty": "Прикладная математика",
        "group": "ПМ-24-1",
        "password": "новый пароль 2026",
        "confirm_password": "новый пароль 2026",
    }
    data.update(overrides)
    return data


def _extract_csrf_token(response_content: str) -> str:
    match = CSRF_PATTERN.search(response_content)
    assert match is not None, "CSRF hidden input is missing"
    return match.group(1)


def _request_with_user(path: str = "/missing/") -> HttpRequest:
    request = RequestFactory().get(path)
    request.user = AnonymousUser()  # type: ignore[attr-defined]
    return request


@pytest.mark.parametrize(
    ("role", "expected_links", "unexpected_links"),
    [
        (
            "anonymous",
            ("/auth/login/", "/auth/register/"),
            ("/auth/session/logout/", "/account/", "/admin/"),
        ),
        ("reader", ("/account/",), ("/auth/register/", "/admin/")),
        ("librarian", ("/account/", "/admin/"), ("/auth/register/",)),
        ("admin", ("/account/", "/admin/"), ("/auth/register/",)),
    ],
)
def test_navigation_renders_role_controls(
    role: str,
    expected_links: tuple[str, ...],
    unexpected_links: tuple[str, ...],
) -> None:
    request = _request_with_user("/")
    content = force_str(
        render_to_string(
            "includes/_navigation.html",
            {"ui_role": role, "ui_username": "demo_reader"},
            request=request,
        )
    )
    for expected in expected_links:
        assert expected in content
    for unexpected in unexpected_links:
        assert unexpected not in content
    if role == "anonymous":
        assert 'action="/auth/session/logout/"' not in content
    else:
        assert 'method="post" action="/auth/session/logout/"' in content
        assert 'name="csrfmiddlewaretoken"' in content


def test_base_template_uses_vite_manifest_and_accessibility_hooks(client: Client) -> None:
    manifest_path = Path(settings.BASE_DIR) / "static" / "dist" / ".vite" / "manifest.json"
    assert manifest_path.exists(), "Run `npm run build` before UI tests"

    response = client.get("/ui/reference/")
    assert response.status_code == 200
    html = response.content.decode()
    assert 'href="#main-content"' in html
    assert 'id="main-content"' in html
    assert '<link rel="stylesheet" href="/static/dist/assets/' in html
    assert '<script type="module" src="/static/dist/assets/' in html
    assert 'name="csrf-token"' in html
    assert "hx-headers=" in html
    assert 'id="ui-live-region"' in html
    assert "Библиотечная система клуба «Среда»" in html


def test_reference_form_renders_crispy_fields_and_htmx_contract(client: Client) -> None:
    response = client.get("/ui/reference/")
    assert response.status_code == 200
    html = response.content.decode()
    assert 'data-controller="form-feedback"' in html
    assert 'hx-post="/ui/reference/"' in html
    assert 'hx-target="#reference-form-region"' in html
    assert 'hx-swap="outerHTML"' in html
    assert 'hx-indicator="#reference-form-indicator"' in html
    assert 'hx-disabled-elt="find button[type=submit]"' in html
    assert 'data-form-feedback-target="submit"' in html
    assert 'name="csrfmiddlewaretoken"' in html
    assert "id_username" in html
    assert "id_password" in html
    assert "aria-describedby" in html
    assert "errorlist" not in html
    assert "Vary" in response.headers
    assert "HX-Request" in response.headers["Vary"]


def test_reference_form_errors_preserve_safe_values_and_clear_passwords(
    client: Client,
) -> None:
    data = _valid_reference_data(
        username="demo_reader",
        password="новый пароль 2026",
        confirm_password="другой пароль 2026",
    )
    response = client.post("/ui/reference/", data)
    assert response.status_code == 200
    html = response.content.decode()
    assert 'id="reference-form-errors"' in html
    assert 'role="alert"' in html
    assert "Форма не отправлена: проверьте ошибки в полях." in html
    assert "Это имя пользователя уже занято. Выберите другое — регистр букв не важен." in html
    assert "Пароли не совпадают." in html
    assert 'aria-invalid="true"' in html
    assert 'aria-describedby="id_username-error"' in html
    assert 'id="id_username-error"' in html
    assert 'class="errorlist' in html
    assert 'value="demo_reader"' in html
    assert 'value="Соколова"' in html
    assert 'value="Анна"' in html
    assert 'value="Прикладная математика"' in html
    assert 'value="ПМ-24-1"' in html
    assert 'value="новый пароль 2026"' not in html
    assert 'value="другой пароль 2026"' not in html
    assert 'aria-describedby="id_confirm_password-error"' in html

    short = client.post(
        "/ui/reference/",
        _valid_reference_data(password="short", confirm_password="short"),
    )
    assert short.status_code == 200
    short_html = short.content.decode()
    assert "Пароль должен содержать от 15 до 128 символов." in short_html
    assert 'value="short"' not in short_html


def test_reference_form_non_field_error_is_rendered(client: Client) -> None:
    response = client.post("/ui/reference/", _valid_reference_data(username="server_error"))
    assert response.status_code == 200
    html = response.content.decode()
    assert 'id="reference-form-errors"' in html
    assert "Не удалось обработать форму. Проверьте данные и попробуйте снова." in html
    assert 'class="errorlist' in html


def test_reference_form_success_full_page_and_htmx_partial(client: Client) -> None:
    response = client.post("/ui/reference/", _valid_reference_data())
    assert response.status_code == 200
    html = response.content.decode()
    assert "Форма успешно отправлена" in html
    assert 'id="reference-form-success"' in html
    assert 'data-autofocus="true"' in html
    assert "Vary" in response.headers
    assert "HX-Request" in response.headers["Vary"]

    partial = client.post(
        "/ui/reference/",
        _valid_reference_data(username="another_reader"),
        HTTP_HX_REQUEST="true",
    )
    assert partial.status_code == 200
    partial_html = partial.content.decode()
    assert "<!DOCTYPE html>" not in partial_html
    assert 'id="reference-form-region"' in partial_html
    assert "Форма успешно отправлена" in partial_html
    assert "HX-Request" in partial.headers["Vary"]


def test_reference_form_htmx_error_returns_partial_with_focus_contract(client: Client) -> None:
    response = client.post(
        "/ui/reference/",
        _valid_reference_data(username="demo_reader", password="short", confirm_password="short"),
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 200
    html = response.content.decode()
    assert "<!DOCTYPE html>" not in html
    assert 'id="reference-form-region"' in html
    assert 'data-form-feedback-has-errors-value="true"' in html
    assert 'id="reference-form-errors"' in html
    assert 'data-form-feedback-target="summary"' in html
    assert 'value="demo_reader"' in html
    assert 'value="short"' not in html
    assert "HX-Request" in response.headers["Vary"]


def test_reference_panel_partial_and_fallback(client: Client) -> None:
    full = client.get("/ui/reference/panel/?q=алгоритм")
    assert full.status_code == 200
    assert "<!DOCTYPE html>" in full.content.decode()
    assert "Результаты демо-панели" in full.content.decode()

    error_partial = client.get("/ui/reference/panel/?q=error", HTTP_HX_REQUEST="true")
    assert error_partial.status_code == 200
    html = error_partial.content.decode()
    assert "<!DOCTYPE html>" not in html
    assert 'data-form-feedback-target="summary"' in html
    assert "Не удалось загрузить панель" in html
    assert "Повторить" in html
    assert 'hx-get="/ui/reference/panel/?q=error"' in html
    assert "HX-Request" in error_partial.headers["Vary"]

    empty_partial = client.get("/ui/reference/panel/?q=empty", HTTP_HX_REQUEST="true")
    assert empty_partial.status_code == 200
    assert "Ничего не найдено" in empty_partial.content.decode()


def test_recovery_reference_does_not_echo_code_or_passwords(client: Client) -> None:
    response = client.get("/ui/reference/recovery/")
    assert response.status_code == 200
    assert 'inputmode="numeric"' in response.content.decode()

    invalid = client.post(
        "/ui/reference/recovery/",
        {
            "code": "00123456",
            "password": "short",
            "confirm_password": "different",
        },
    )
    assert invalid.status_code == 200
    html = invalid.content.decode()
    assert "id_recovery-code" in html or "id_code" in html
    assert "Код недействителен, истёк или уже использован." not in html or "errorlist" in html
    assert 'value="00123456"' not in html
    assert 'value="short"' not in html
    assert 'value="different"' not in html
    assert 'aria-invalid="true"' in html
    assert 'class="errorlist' in html

    valid = client.post(
        "/ui/reference/recovery/",
        {
            "code": "00123456",
            "password": "новый пароль 2026",
            "confirm_password": "новый пароль 2026",
        },
    )
    assert valid.status_code == 200
    valid_html = valid.content.decode()
    assert "Пароль изменён" in valid_html
    assert 'value="00123456"' not in valid_html


def test_csrf_rejected_without_token_and_accepted_from_form_or_htmx_header() -> None:
    client = Client(enforce_csrf_checks=True)
    get_response = client.get("/ui/reference/")
    assert get_response.status_code == 200
    token = _extract_csrf_token(get_response.content.decode())

    rejected = client.post("/ui/reference/", _valid_reference_data())
    assert rejected.status_code == 403
    rejected_html = rejected.content.decode()
    assert "Доступ запрещён" in rejected_html
    assert "Traceback" not in rejected_html
    assert "CSRF verification failed" not in rejected_html

    accepted = client.post(
        "/ui/reference/",
        {**_valid_reference_data(), "csrfmiddlewaretoken": token},
    )
    assert accepted.status_code == 200
    assert "Форма успешно отправлена" in accepted.content.decode()

    header_client = Client(enforce_csrf_checks=True)
    header_get = header_client.get("/ui/reference/")
    header_token = _extract_csrf_token(header_get.content.decode())
    accepted_htmx = header_client.post(
        "/ui/reference/",
        _valid_reference_data(username="header_reader"),
        HTTP_HX_REQUEST="true",
        HTTP_X_CSRFTOKEN=header_token,
    )
    assert accepted_htmx.status_code == 200
    assert "Форма успешно отправлена" in accepted_htmx.content.decode()


def test_error_pages_have_status_and_short_messages(client: Client) -> None:
    not_found = client.get("/missing-page/")
    assert not_found.status_code == 404
    html_404 = not_found.content.decode()
    assert "Страница не найдена" in html_404
    assert "Возможно, ссылка устарела или книга не найдена." in html_404
    assert 'href="/catalog/"' in html_404
    assert "Traceback" not in html_404
    assert "Exception" not in html_404

    forbidden = views.error_403(_request_with_user("/current-page/"), Exception("denied"))
    assert forbidden.status_code == 403
    forbidden_html = forbidden.content.decode()
    assert "Доступ запрещён" in forbidden_html
    assert "У вас нет прав для открытия этой страницы." in forbidden_html
    assert 'href="/catalog/"' in forbidden_html
    assert "Traceback" not in forbidden_html

    server_error = views.error_500(_request_with_user("/current-page/?x=1"))
    assert server_error.status_code == 500
    server_error_html = server_error.content.decode()
    assert "Ошибка на сервере" in server_error_html
    assert (
        "Не удалось обработать запрос. Попробуйте обновить страницу чуть позже."
        in server_error_html
    )
    assert "Повторить" in server_error_html
    assert 'href="/current-page/?x=1"' in server_error_html
    assert "Traceback" not in server_error_html

    unavailable = views.service_unavailable(_request_with_user("/current-page/?x=1"))
    assert unavailable.status_code == 503
    unavailable_html = unavailable.content.decode()
    assert "Сервис временно недоступен" in unavailable_html
    assert (
        "Сервис ненадолго недоступен. Попробуйте ещё раз через несколько минут." in unavailable_html
    )
    assert "Повторить" in unavailable_html
    assert 'href="/current-page/?x=1"' in unavailable_html


def test_home_redirects_to_catalog(client: Client) -> None:
    response = client.get("/")
    assert response.status_code == 302
    assert response["Location"] == "/catalog/"
