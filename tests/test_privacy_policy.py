from __future__ import annotations

from unittest.mock import patch

from django.test import Client
from django.urls import reverse


def test_privacy_policy_page_renders_operator_and_uz4_details() -> None:
    client = Client()
    response = client.get(reverse("web:privacy"))

    assert response.status_code == 200
    html = response.content.decode("utf-8")
    assert "152-ФЗ" in html
    assert "УЗ-4" in html  # noqa: RUF001
    assert "студенческий клуб «Среда»" in html
    assert "СИЭУиП" in html
    assert "Владимир Васильевич Панасеня" in html
    assert "sreda.online.official3@gmail.com" in html
    assert "Argon2id" in html
    assert 'id="privacy-dialog"' in html


def test_register_page_and_footer_link_to_privacy_lightbox() -> None:
    client = Client()
    with patch("accounts.views._directory_suggestions", return_value=((), (), ())):
        response = client.get(reverse("web:accounts:register"))

    assert response.status_code == 200
    html = response.content.decode("utf-8")
    privacy_url = reverse("web:privacy")
    assert f'href="{privacy_url}"' in html
    assert 'data-action="click->privacy-dialog#open"' in html
    assert 'data-controller="privacy-dialog"' in html
    assert 'id="privacy-dialog"' in html
