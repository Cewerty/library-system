from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from django.test import Client
from django.utils import timezone

from audit.models import AuditEvent
from tests.factories import (
    make_author,
    make_book,
    make_book_copy,
    make_category,
    make_loan,
    make_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def test_public_catalog_html_and_partials_expose_only_inv23_fields_and_computed_availability() -> (
    None
):
    category = make_category(name="Публичная категория QA")
    author = make_author(name="Публичный автор QA")
    book = make_book(
        title="Публичная книга QA",
        category=category,
        authors=[author],
        isbn="QA-PUBLIC-ISBN",
    )
    free_copy = make_book_copy(book=book, inventory_number="QA-SECRET-INV-FREE")
    loaned_copy = make_book_copy(book=book, inventory_number="QA-SECRET-INV-LOAN")
    owner = make_user(
        username="qa_secret_owner",
        first_name="СекретноеИмя",
        last_name="СекретнаяФамилия",
        faculty="СекретныйФакультет",
        group="СекретнаяГруппа",
        role="reader",
    )
    loan = make_loan(copy=loaned_copy, reader=owner, status="ACTIVE")
    AuditEvent.objects.create(
        actor=owner,
        action="loan.issued",
        entity_type="loan",
        entity_id=int(loan.pk),
        correlation_id=uuid4(),
        payload={"note": "QA_AUDIT_SECRET_PAYLOAD"},
    )

    viewer = make_user(role="reader", username="qa_catalog_viewer")
    reader_client = Client()
    reader_client.force_login(viewer)
    forbidden = (
        "QA-SECRET-INV-FREE",
        "QA-SECRET-INV-LOAN",
        "inventory_number",
        "qa_secret_owner",
        "СекретноеИмя",
        "СекретнаяФамилия",
        "СекретныйФакультет",
        "СекретнаяГруппа",
        "loan.issued",
        "QA_AUDIT_SECRET_PAYLOAD",
    )
    for client in (Client(), reader_client):
        responses = [
            client.get("/catalog/"),
            client.get("/catalog/", HTTP_HX_REQUEST="true"),
            client.get(f"/catalog/{book.pk}/"),
        ]
        for response in responses:
            assert response.status_code == 200
            body = response.content.decode()
            assert book.title in body
            assert author.name in body
            assert category.name in body
            assert book.isbn in body
            assert "Доступно: 1 экз." in body
            for secret in forbidden:
                assert secret not in body
        assert "<!DOCTYPE html>" not in responses[1].content.decode()

    # Availability is computed from copies and active loans: 2 -> 1 -> 2.
    loan.status = "RETURNED"
    loan.closed_at = loan.issued_at + timedelta(hours=1)
    loan.save(update_fields=["status", "closed_at"])
    detail_after = Client().get(f"/catalog/{book.pk}/")
    list_after = Client().get("/catalog/")
    assert "Доступно: 2 экз." in detail_after.content.decode()
    assert "Доступно: 2 экз." in list_after.content.decode()
    assert free_copy.pk is not None


def test_archive_query_tampering_does_not_reveal_archived_books_to_anonymous_or_reader() -> None:
    active = make_book(title="Активная публичная книга QA")
    archived = make_book(title="Секретная архивная книга QA")
    archived.archived_at = timezone.now()
    archived.save(update_fields=["archived_at"])
    make_book_copy(book=archived, inventory_number="QA-ARCH-INV")

    reader = make_user(role="reader")
    reader_client = Client()
    reader_client.force_login(reader)
    tampered_params = (
        {"archived": "1"},
        {"include_archived": "1"},
        {"archived": "true", "include_archived": "yes"},
        {"archived": "on"},
    )
    for client in (Client(), reader_client):
        for params in tampered_params:
            response = client.get("/catalog/", params)
            assert response.status_code == 200
            body = response.content.decode()
            assert active.title in body
            assert archived.title not in body
            assert "QA-ARCH-INV" not in body
            assert "Показать архивные книги" not in body

            detail = client.get(f"/catalog/{archived.pk}/", params)
            assert detail.status_code == 404
            assert archived.title not in detail.content.decode()
