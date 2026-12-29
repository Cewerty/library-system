# ruff: noqa: RUF001
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Protocol, cast
from uuid import uuid4

import pytest
from django.db import DatabaseError
from django.test import Client
from django.utils import timezone

from accounts.cookies import ACCESS_COOKIE_NAME
from accounts.models import User
from accounts.runtime import get_token_service
from audit.models import AuditEvent
from catalog import queries as catalog_queries
from catalog.models import Book, BookCopy
from catalog.services import LocalCatalogService
from tests.factories import (
    make_author,
    make_book,
    make_book_copy,
    make_category,
    make_loan,
    make_user,
)
from web.catalog_views import BookCard

pytestmark = [
    pytest.mark.integration,
    pytest.mark.django_db,
    pytest.mark.urls("tests.feat02.urls"),
]


class _HasContext(Protocol):
    @property
    def context(self) -> object: ...


def _ids_from_context(response: _HasContext) -> list[int]:
    context = cast("Mapping[str, object]", response.context)
    books = cast("Sequence[BookCard]", context["books"])
    return [int(book.book_id) for book in books]


def test_search_trim_case_insensitive_title_author_and_multiple_matches(
    client: Client,
) -> None:
    category = make_category(name="Информатика")
    other_category = make_category(name="Математика")
    author_match = make_author(name="Соколова Анна")
    author_match2 = make_author(name="Соколова Мария")
    book1 = make_book(
        title="Основы Алгоритмов",
        category=category,
        authors=[author_match, author_match2],
        isbn="111",
    )
    book2 = make_book(
        title="Другая книга",
        category=other_category,
        authors=[make_author(name="Иванов Пётр")],
        isbn="222",
    )
    book3 = make_book(
        title="Основы алгоритмов и структур данных",
        category=category,
        authors=[make_author(name="Мельников")],
        isbn="333",
    )

    response = client.get("/catalog/", {"q": "  сОкОлОвА  "})
    assert response.status_code == 200
    ids = _ids_from_context(response)
    assert ids.count(int(book1.pk)) == 1
    assert ids.count(int(book3.pk)) == 0
    assert int(book2.pk) not in ids

    title_search = client.get("/catalog/", {"q": "алгоритм"})
    assert title_search.status_code == 200
    assert set(_ids_from_context(title_search)) == {int(book1.pk), int(book3.pk)}

    # Very long query is not rejected by an artificial limit.
    long_query = "А" * 1500
    long_response = client.get("/catalog/", {"q": long_query})
    assert long_response.status_code == 200
    long_html = long_response.content.decode()
    assert "Ничего не найдено" in long_html
    query_input_tag = long_html.split('id="catalog-q"')[1].split(">")[0]
    assert "maxlength" not in query_input_tag

    # Search matches title and Author.name case-insensitively and trims edges.
    lower = client.get("/catalog/", {"q": "  основы  "})
    assert lower.status_code == 200
    assert set(_ids_from_context(lower)) == {int(book1.pk), int(book3.pk)}

    author_case = client.get("/catalog/", {"q": "соколова"})
    assert set(_ids_from_context(author_case)) == {int(book1.pk)}

    partial = client.get(
        "/catalog/",
        {"q": "  Соколова  "},
        HTTP_HX_REQUEST="true",
    )
    assert partial.status_code == 200
    partial_html = partial.content.decode()
    assert "<!DOCTYPE html>" not in partial_html
    assert "Основы Алгоритмов" in partial_html
    assert "HX-Request" in partial.headers["Vary"]
    push_url = partial.headers["HX-Push-Url"]
    assert push_url.startswith("/catalog/?q=")
    assert "  " not in push_url
    assert "category=" not in push_url
    assert "available=" not in push_url


def test_category_filter_and_invalid_category_stub(client: Client) -> None:
    active = make_category(name="Информатика")
    archived_category = make_category(name="Архивная категория")
    archived_category.archived_at = timezone.now()
    archived_category.save(update_fields=["archived_at"])
    book = make_book(title="Книга Информатики", category=active)
    make_book(title="Книга другой категории", category=make_category(name="История"))

    filtered = client.get("/catalog/", {"category": str(active.pk)})
    assert filtered.status_code == 200
    assert _ids_from_context(filtered) == [int(book.pk)]
    html = filtered.content.decode()
    assert "Информатика" in html
    assert "Архивная категория" not in html

    for invalid in ("not-a-category", "999999", str(archived_category.pk)):
        response = client.get("/catalog/", {"category": invalid})
        assert response.status_code == 200
        body = response.content.decode()
        assert "Ничего не найдено" in body
        assert "Не удалось обработать" not in body
        assert "errorlist" not in body
        if invalid != str(archived_category.pk):
            assert "Архивная категория" not in body

    partial = client.get(
        "/catalog/",
        {"category": "unknown"},
        HTTP_HX_REQUEST="true",
    )
    assert partial.status_code == 200
    partial_html = partial.content.decode()
    assert "Ничего не найдено" in partial_html
    assert 'data-autofocus="true"' in partial_html


def test_availability_filter_is_applied_before_pagination_and_total(client: Client) -> None:
    reader = make_user(role="reader")
    available_books: list[Book] = []
    for number in range(1, 14):
        book = make_book(title=f"Доступная книга {number:02d}")
        make_book_copy(book=book, inventory_number=f"AVAIL-{number:02d}")
        available_books.append(book)
    unavailable = make_book(title="Совсем недоступная книга")
    unavailable_copy = make_book_copy(book=unavailable, inventory_number="UNAVAIL-1")
    make_loan(copy=unavailable_copy, reader=reader, status="ACTIVE")

    page1 = client.get("/catalog/", {"available": "1"})
    assert page1.status_code == 200
    page1_ids = _ids_from_context(page1)
    assert len(page1_ids) == 12
    assert int(unavailable.pk) not in page1_ids
    html1 = page1.content.decode()
    assert "Найдено книг: 13" in html1
    assert "page=2" in html1
    assert "available=1" in html1

    page2 = client.get("/catalog/", {"available": "1", "page": "2"})
    assert page2.status_code == 200
    page2_ids = _ids_from_context(page2)
    assert len(page2_ids) == 1
    assert "Найдено книг: 13" in page2.content.decode()
    assert set(page1_ids).isdisjoint(page2_ids)
    assert set(page1_ids + page2_ids) == {int(book.pk) for book in available_books}

    all_books = client.get("/catalog/")
    assert all_books.status_code == 200
    assert "Найдено книг: 14" in all_books.content.decode()


def test_pagination_is_stable_for_identical_titles_without_duplicates(client: Client) -> None:
    category = make_category(name="Одинаковые")
    books = [make_book(title="Одинаковое название", category=category) for _ in range(13)]
    expected_order = [int(book.pk) for book in sorted(books, key=lambda b: (b.title, int(b.pk)))]

    page1 = client.get("/catalog/", {"q": "одинаковое", "page": "1"})
    page2 = client.get("/catalog/", {"q": "одинаковое", "page": "2"})
    assert page1.status_code == 200
    assert page2.status_code == 200
    ids1 = _ids_from_context(page1)
    ids2 = _ids_from_context(page2)
    assert len(ids1) == 12
    assert len(ids2) == 1
    assert ids1 + ids2 == expected_order
    assert len(set(ids1 + ids2)) == 13
    assert "q=%D0%BE" in page1.content.decode() or "q=" in page1.content.decode()
    assert "page=2" in page1.content.decode()
    assert "page=1" in page2.content.decode()
    assert "Найдено книг: 13" in page1.content.decode()


def test_availability_is_computed_from_copies_and_loans_two_one_two(client: Client) -> None:
    reader = make_user(role="reader")
    book = make_book(title="Книга с двумя экземплярами", isbn="ISBN-2")
    copy1 = make_book_copy(book=book, inventory_number="AV-1")
    make_book_copy(book=book, inventory_number="AV-2")

    detail = client.get(f"/catalog/{book.pk}/")
    assert detail.status_code == 200
    assert "Доступно: 2 экз." in detail.content.decode()
    assert "Есть свободные экземпляры." in detail.content.decode()
    listing = client.get("/catalog/", {"q": "двумя экземплярами"})
    assert "Доступно: 2 экз." in listing.content.decode()

    loan = make_loan(copy=copy1, reader=reader, status="ACTIVE")
    detail_one = client.get(f"/catalog/{book.pk}/")
    assert "Доступно: 1 экз." in detail_one.content.decode()
    listing_one = client.get("/catalog/", {"q": "двумя экземплярами"})
    assert "Доступно: 1 экз." in listing_one.content.decode()

    loan.status = "RETURNED"
    loan.closed_at = timezone.now()
    loan.save(update_fields=["status", "closed_at"])
    detail_two = client.get(f"/catalog/{book.pk}/")
    assert "Доступно: 2 экз." in detail_two.content.decode()
    listing_two = client.get("/catalog/", {"q": "двумя экземплярами"})
    assert "Доступно: 2 экз." in listing_two.content.decode()

    # DAMAGED, LOST, WRITTEN_OFF, archived copies and archived books are not
    # available; ON_LOAN is not a stored status.
    excluded = make_book(title="Книга без свободных")
    make_book_copy(book=excluded, status=BookCopy.Status.OK, archived_at=timezone.now())
    make_book_copy(book=excluded, status=BookCopy.Status.DAMAGED)
    make_book_copy(book=excluded, status=BookCopy.Status.LOST)
    make_book_copy(book=excluded, status=BookCopy.Status.WRITTEN_OFF)
    available_copy = make_book_copy(book=excluded, status=BookCopy.Status.OK)
    make_loan(copy=available_copy, reader=reader, status="ACTIVE")

    excluded_detail = client.get(f"/catalog/{excluded.pk}/")
    assert excluded_detail.status_code == 200
    excluded_html = excluded_detail.content.decode()
    assert "Нет свободных экземпляров" in excluded_html
    assert "Сейчас книгу взять нельзя" in excluded_html
    assert "Доступно:" not in excluded_html
    assert "ON_LOAN" not in excluded_html

    archived_book = make_book(title="Архивная книга с экземпляром")
    make_book_copy(book=archived_book, status=BookCopy.Status.OK)
    archived_book.archived_at = timezone.now()
    archived_book.save(update_fields=["archived_at"])
    assert client.get(f"/catalog/{archived_book.pk}/").status_code == 404


def _jwt_client(user: User) -> Client:
    pair = get_token_service().issue_session(user)
    client = Client()
    client.cookies[ACCESS_COOKIE_NAME] = pair.access_token
    return client


def test_archive_visibility_and_detail_access(client: Client) -> None:
    archived = make_book(title="Скрытая архивная книга")
    make_book_copy(book=archived, inventory_number="ARCH-INV-1")
    archived.archived_at = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    archived.save(update_fields=["archived_at"])
    active = make_book(title="Активная книга")
    make_book_copy(book=active, inventory_number="ACTIVE-INV-1")

    anonymous = client.get("/catalog/")
    assert anonymous.status_code == 200
    assert "Скрытая архивная книга" not in anonymous.content.decode()
    assert "Открытые сведения" in anonymous.content.decode()
    assert client.get("/catalog/", {"archived": "1"}).status_code == 200
    assert (
        "Скрытая архивная книга" not in client.get("/catalog/", {"archived": "1"}).content.decode()
    )
    assert client.get(f"/catalog/{archived.pk}/").status_code == 404
    assert client.get(f"/catalog/{archived.pk}/", {"archived": "1"}).status_code == 404

    reader = make_user(role="reader")
    reader_client = _jwt_client(reader)
    assert (
        "Скрытая архивная книга"
        not in reader_client.get("/catalog/", {"archived": "1"}).content.decode()
    )
    assert reader_client.get(f"/catalog/{archived.pk}/").status_code == 404
    assert "Показать архивные книги" not in reader_client.get("/catalog/").content.decode()

    librarian = make_user(role="librarian")
    # A Django staff session alone must not authenticate the public catalog
    # route (ADR-0002: ordinary routes accept only JWT).
    session_only = Client()
    session_only.force_login(librarian)
    assert "Показать архивные книги" not in session_only.get("/catalog/").content.decode()
    assert (
        "Скрытая архивная книга"
        not in session_only.get("/catalog/", {"archived": "1"}).content.decode()
    )

    librarian_client = _jwt_client(librarian)
    assert "Показать архивные книги" in librarian_client.get("/catalog/").content.decode()
    default_staff = librarian_client.get("/catalog/")
    assert "Скрытая архивная книга" not in default_staff.content.decode()
    staff_archived = librarian_client.get("/catalog/", {"archived": "1"})
    assert staff_archived.status_code == 200
    assert "Скрытая архивная книга" in staff_archived.content.decode()
    archived_detail = librarian_client.get(f"/catalog/{archived.pk}/")
    assert archived_detail.status_code == 200
    archived_html = archived_detail.content.decode()
    assert "Скрытая архивная книга" in archived_html
    assert "Нет свободных экземпляров" in archived_html
    assert "ARCH-INV-1" not in archived_html

    admin = make_user(role="admin")
    admin_client = _jwt_client(admin)
    assert (
        "Скрытая архивная книга"
        in admin_client.get("/catalog/", {"archived": "1"}).content.decode()
    )


def test_anonymous_html_and_partials_expose_only_inv23_fields(client: Client) -> None:
    category = make_category(name="Категория публичная")
    author = make_author(name="Публичный Автор")
    book = make_book(
        title="Публичное название",
        category=category,
        authors=[author],
        isbn="978-PUBLIC-ISBN",
    )
    free_copy = make_book_copy(book=book, inventory_number="SECRET-INV-001")
    loaned_copy = make_book_copy(book=book, inventory_number="SECRET-INV-002")
    reader = make_user(
        username="SECRET_USERNAME",
        first_name="SECRET_FIRST",
        last_name="SECRET_LAST",
        faculty="SECRET_FACULTY",
        group="SECRET_GROUP",
        role="reader",
    )
    loan = make_loan(copy=loaned_copy, reader=reader, status="ACTIVE")
    service = LocalCatalogService()
    librarian = make_user(role="librarian")
    service.create_author(librarian, name="Аудит Автор", correlation_id=uuid4())
    AuditEvent.objects.create(
        actor=reader,
        action="loan.issued",
        entity_type="loan",
        entity_id=int(loan.pk),
        correlation_id=uuid4(),
        payload={"secret": "must-not-leak"},
    )

    responses = [
        client.get("/catalog/"),
        client.get("/catalog/", HTTP_HX_REQUEST="true"),
        client.get(f"/catalog/{book.pk}/"),
    ]
    assert all(response.status_code == 200 for response in responses)
    for response in responses:
        html = response.content.decode()
        assert "Публичное название" in html
        assert "Публичный Автор" in html
        assert "Категория публичная" in html
        assert "978-PUBLIC-ISBN" in html
        assert "Доступно: 1 экз." in html
        assert "SECRET-INV-001" not in html
        assert "SECRET-INV-002" not in html
        assert "inventory_number" not in html
        assert "SECRET_USERNAME" not in html
        assert "SECRET_FIRST" not in html
        assert "SECRET_LAST" not in html
        assert "SECRET_FACULTY" not in html
        assert "SECRET_GROUP" not in html
        assert "loan.issued" not in html
        assert "must-not-leak" not in html
        assert "book.created" not in html
    partial = responses[1]
    assert "<!DOCTYPE html>" not in partial.content.decode()
    assert "HX-Request" in partial.headers["Vary"]
    assert "HX-Request" in responses[0].headers["Vary"]
    assert free_copy.pk is not None


def test_htmx_ui_contract_focus_loading_empty_and_error_states(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_book(
        title="Книга " + "очень длинное название " * 8,
        category=make_category(name="Длинные названия"),
        isbn="",
    )
    full = client.get("/catalog/")
    assert full.status_code == 200
    html = full.content.decode()
    assert "<!DOCTYPE html>" in html
    assert "HX-Request" in full.headers["Vary"]
    assert 'method="get"' in html
    assert 'action="/catalog/"' in html
    assert 'hx-get="/catalog/"' in html
    assert 'hx-target="#catalog-results"' in html
    assert 'hx-swap="innerHTML"' in html
    assert 'hx-push-url="true"' in html
    assert 'hx-indicator="#catalog-indicator"' in html
    assert 'hx-disabled-elt="find button[type=submit]"' in html
    assert 'data-controller="form-feedback"' in html
    assert "htmx:afterSwap->form-feedback#handleAfterSwap" in html
    assert 'id="catalog-indicator"' in html
    assert 'aria-live="polite"' in html
    assert 'for="catalog-q"' in html
    assert 'for="catalog-category"' in html
    assert 'for="catalog-available"' in html
    assert "maxlength" not in html.split('id="catalog-q"')[1].split(">")[0]
    assert "break-anywhere" in html
    assert "grid-cols-1" in html
    assert 'data-autofocus="true"' not in html

    partial = client.get("/catalog/", {"q": "книга"}, HTTP_HX_REQUEST="true")
    assert partial.status_code == 200
    partial_html = partial.content.decode()
    assert "<!DOCTYPE html>" not in partial_html
    assert 'id="catalog-results-title"' in partial_html
    assert 'tabindex="-1"' in partial_html
    assert 'data-autofocus="true"' in partial_html
    assert 'data-form-feedback-target="status"' in partial_html
    assert "HX-Request" in partial.headers["Vary"]

    no_match = client.get("/catalog/", {"q": "нет такой книги"}, HTTP_HX_REQUEST="true")
    assert no_match.status_code == 200
    no_match_html = no_match.content.decode()
    assert "Ничего не найдено" in no_match_html
    assert 'data-autofocus="true"' in no_match_html
    assert 'id="catalog-results-title"' in no_match_html

    def fail_search(*, q: str, category_id: int | None, include_archived: bool) -> list[int]:
        del q, category_id, include_archived
        raise DatabaseError("synthetic db failure")

    monkeypatch.setattr(catalog_queries, "search_book_ids", fail_search)
    error_response = client.get(
        "/catalog/",
        {"q": "книга", "available": "1"},
        HTTP_HX_REQUEST="true",
    )
    assert error_response.status_code == 200
    error_html = error_response.content.decode()
    assert "<!DOCTYPE html>" not in error_html
    assert "Не удалось загрузить каталог" in error_html
    assert "Повторить" in error_html
    assert 'hx-get="/catalog/?' in error_html
    assert 'data-autofocus="true"' in error_html


def test_empty_catalog_state(client: Client) -> None:
    response = client.get("/catalog/")
    assert response.status_code == 200
    html = response.content.decode()
    assert "Каталог пока пуст" in html
    assert "Ничего не найдено" not in html
    partial = client.get("/catalog/", HTTP_HX_REQUEST="true")
    assert partial.status_code == 200
    assert "Каталог пока пуст" in partial.content.decode()
    assert 'data-autofocus="true"' in partial.content.decode()


def test_detail_page_and_method_limits(client: Client) -> None:
    book = make_book(title="Карточка книги", isbn="ISBN-DETAIL")
    author = make_author(name="Автор Карточки")
    book.authors.add(author)
    make_book_copy(book=book, inventory_number="DETAIL-INV")

    detail = client.get(f"/catalog/{book.pk}/")
    assert detail.status_code == 200
    html = detail.content.decode()
    assert "Карточка книги" in html
    assert "Автор Карточки" in html
    assert "ISBN-DETAIL" in html
    assert "Доступно: 1 экз." in html
    assert "DETAIL-INV" not in html
    assert "Назад в каталог" in html
    assert client.get("/catalog/999999/").status_code == 404
    assert client.post("/catalog/").status_code == 405
    assert client.post(f"/catalog/{book.pk}/").status_code == 405
