# ruff: noqa: RUF001
from __future__ import annotations

import html as html_module
import http.client
import re
import urllib.request
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import pytest
from django.test import Client
from django.utils import timezone

from catalog.contracts import CatalogConflictError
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

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

_CARD_ID_RE = re.compile(r'id="catalog-book-(\d+)-title"')
_HREF_RE = re.compile(r'href="([^"]+)"')


def _card_book_ids(html: str) -> list[int]:
    return [int(raw) for raw in _CARD_ID_RE.findall(html)]


def _page_href(html: str, page: int) -> str:
    for raw_href in _HREF_RE.findall(html):
        href = html_module.unescape(raw_href)
        parsed = urlparse(href)
        if parsed.path != "/catalog/":
            continue
        values = parse_qs(parsed.query).get("page")
        if values == [str(page)]:
            return href
    raise AssertionError(f"Pagination link for page {page} was not found")


def _forbidden_network(*args: object, **kwargs: object) -> object:
    del args, kwargs
    raise AssertionError("Catalog operations must not perform external network requests")


def test_search_substring_title_author_case_insensitive_trim_and_once_per_book() -> None:
    client = Client()
    category = make_category(name="Поиск QA")
    author_a = make_author(name="Соколова Анна")
    author_b = make_author(name="Соколова Мария")
    other_author = make_author(name="Иванов Пётр")
    book_two_matching_authors = make_book(
        title="Алгоритмы и структуры",
        category=category,
        authors=[author_a, author_b],
    )
    book_title_match = make_book(
        title="Основы алгоритмов",
        category=category,
        authors=[other_author],
    )
    book_no_match = make_book(
        title="История искусства",
        category=category,
        authors=[make_author(name="Петров Иван")],
    )

    # Substring author search in another case with surrounding spaces: a book
    # with two matching authors must still appear exactly once.
    author_response = client.get("/catalog/", {"q": "  оКоЛоВ  "})
    assert author_response.status_code == 200
    author_html = author_response.content.decode()
    assert _card_book_ids(author_html) == [int(book_two_matching_authors.pk)]

    # Substring title search is also case-insensitive and trimmed.
    title_response = client.get("/catalog/", {"q": "  оСнОвЫ  "})
    assert title_response.status_code == 200
    title_html = title_response.content.decode()
    assert _card_book_ids(title_html) == [int(book_title_match.pk)]
    assert int(book_no_match.pk) not in _card_book_ids(title_html)

    # A query matching both title and author returns each book once in the
    # stable (title, id) order.
    combined_response = client.get("/catalog/", {"q": "  АЛГОРИТМ  "})
    assert combined_response.status_code == 200
    expected_order = [
        int(book.pk)
        for book in sorted(
            [book_two_matching_authors, book_title_match],
            key=lambda book: (book.title, int(book.pk)),
        )
    ]
    assert _card_book_ids(combined_response.content.decode()) == expected_order


def test_invalid_nonexistent_and_archived_category_filters_show_empty_stub() -> None:
    client = Client()
    active_category = make_category(name="Активная категория")
    archived_category = make_category(name="Архивная категория")
    archived_category.archived_at = timezone.now()
    archived_category.save(update_fields=["archived_at"])
    visible_book = make_book(title="Видимая книга категории", category=active_category)
    archived_category_book = make_book(title="Книга архивной категории", category=archived_category)

    for raw_category in ("broken", "99999999", str(archived_category.pk)):
        response = client.get("/catalog/", {"category": raw_category})
        assert response.status_code == 200
        body = response.content.decode()
        assert "Ничего не найдено" in body
        assert "errorlist" not in body
        assert "Traceback" not in body
        assert visible_book.title not in body
        assert archived_category_book.title not in body

    partial = client.get("/catalog/", {"category": "broken"}, HTTP_HX_REQUEST="true")
    assert partial.status_code == 200
    partial_body = partial.content.decode()
    assert "Ничего не найдено" in partial_body
    assert "<!DOCTYPE html>" not in partial_body


def test_available_filter_keeps_only_books_with_positive_available_count() -> None:
    client = Client()
    reader = make_user(role="reader")
    category = make_category(name="Наличие")
    available = make_book(title="Доступная книга", category=category)
    make_book_copy(book=available, inventory_number="QA-AVAIL-1")
    make_book_copy(book=available, inventory_number="QA-AVAIL-2")
    loaned = make_book(title="Книга в займе", category=category)
    loaned_copy = make_book_copy(book=loaned, inventory_number="QA-AVAIL-LOAN")
    make_loan(copy=loaned_copy, reader=reader, status="ACTIVE")
    damaged = make_book(title="Только повреждённая", category=category)
    make_book_copy(book=damaged, inventory_number="QA-AVAIL-DMG", status=BookCopy.Status.DAMAGED)
    make_book_copy(book=damaged, inventory_number="QA-AVAIL-LOST", status=BookCopy.Status.LOST)
    make_book_copy(
        book=damaged,
        inventory_number="QA-AVAIL-OFF",
        status=BookCopy.Status.WRITTEN_OFF,
    )
    make_book_copy(
        book=damaged,
        inventory_number="QA-AVAIL-ARCH",
        status=BookCopy.Status.OK,
        archived_at=timezone.now(),
    )
    archived = make_book(title="Архивная с экземпляром", category=category)
    make_book_copy(book=archived, inventory_number="QA-AVAIL-ARCH-BOOK")
    archived.archived_at = timezone.now()
    archived.save(update_fields=["archived_at"])

    response = client.get("/catalog/", {"available": "1"})
    assert response.status_code == 200
    body = response.content.decode()
    assert _card_book_ids(body) == [int(available.pk)]
    assert "Найдено книг: 1" in body
    assert "Доступно: 2 экз." in body
    assert loaned.title not in body
    assert damaged.title not in body
    assert archived.title not in body

    unfiltered = client.get("/catalog/")
    assert unfiltered.status_code == 200
    unfiltered_ids = _card_book_ids(unfiltered.content.decode())
    assert int(loaned.pk) in unfiltered_ids
    assert int(damaged.pk) in unfiltered_ids
    assert int(archived.pk) not in unfiltered_ids


def test_pagination_is_stable_by_title_id_and_preserves_filters_between_pages() -> None:
    client = Client()
    category = make_category(name="Пагинация")
    other_category = make_category(name="Другая категория")
    matching: list[Book] = []
    for index in range(13):
        book = make_book(title="Одинаковое название", category=category)
        make_book_copy(book=book, inventory_number=f"QA-PAGE-{index:02d}")
        matching.append(book)
    unavailable = make_book(title="Одинаковое название", category=category)
    other = make_book(title="Одинаковое название", category=other_category)
    make_book_copy(book=other, inventory_number="QA-PAGE-OTHER")

    expected_order = [
        int(book.pk) for book in sorted(matching, key=lambda book: (book.title, int(book.pk)))
    ]
    filters = {"q": "  ОДИНАКОВОЕ  ", "category": str(category.pk), "available": "1"}
    page1 = client.get("/catalog/", {**filters, "page": "1"})
    assert page1.status_code == 200
    page1_html = page1.content.decode()
    page1_ids = _card_book_ids(page1_html)
    assert 0 < len(page1_ids) < len(matching)
    assert "Найдено книг: 13" in page1_html
    assert int(unavailable.pk) not in page1_ids
    assert int(other.pk) not in page1_ids

    page2_href = _page_href(page1_html, 2)
    page2_query = parse_qs(urlparse(page2_href).query)
    assert page2_query.get("q") == ["ОДИНАКОВОЕ"]
    assert page2_query.get("category") == [str(category.pk)]
    assert page2_query.get("available") == ["1"]

    page2 = client.get("/catalog/", {**filters, "page": "2"})
    assert page2.status_code == 200
    page2_html = page2.content.decode()
    page2_ids = _card_book_ids(page2_html)
    assert page1_ids + page2_ids == expected_order
    assert len(set(page1_ids + page2_ids)) == len(matching)
    assert "Найдено книг: 13" in page2_html

    page1_href = _page_href(page2_html, 1)
    back_query = parse_qs(urlparse(page1_href).query)
    assert back_query.get("q") == ["ОДИНАКОВОЕ"]
    assert back_query.get("category") == [str(category.pk)]
    assert back_query.get("available") == ["1"]


def test_book_without_authors_duplicate_isbn_and_trimmed_inventory_unique_without_external_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", _forbidden_network)
    monkeypatch.setattr(http.client.HTTPConnection, "connect", _forbidden_network)
    actor = make_user(role="librarian")
    category = make_category(name="Каталог данных")
    book = make_book(title="Книга с данными", category=category, isbn="")
    service = LocalCatalogService()

    first = service.create_book(
        actor,
        title="  Книга без авторов  ",
        category_id=int(category.pk),
        author_ids=[],
        isbn="  DUP-QA-ISBN  ",
        correlation_id=uuid4(),
    )
    second = service.create_book(
        actor,
        title="Вторая книга с тем же ISBN",
        category_id=int(category.pk),
        isbn="DUP-QA-ISBN",
        correlation_id=uuid4(),
    )
    assert first.authors.count() == 0
    assert second.authors.count() == 0
    assert first.isbn == second.isbn == "DUP-QA-ISBN"
    assert int(first.pk) != int(second.pk)

    copy = service.create_book_copy(
        actor,
        book_id=int(book.pk),
        inventory_number="  QA-TRIM-INV-001  ",
        correlation_id=uuid4(),
    )
    assert copy.inventory_number == "QA-TRIM-INV-001"

    for duplicate in ("QA-TRIM-INV-001", "  QA-TRIM-INV-001  "):
        with pytest.raises(CatalogConflictError):
            service.create_book_copy(
                actor,
                book_id=int(second.pk),
                inventory_number=duplicate,
                correlation_id=uuid4(),
            )

    archived_copy = service.set_book_copy_archived_local(
        actor,
        int(copy.pk),
        archived=True,
        correlation_id=uuid4(),
    )
    assert archived_copy.archived_at is not None
    with pytest.raises(CatalogConflictError):
        service.create_book_copy(
            actor,
            book_id=int(second.pk),
            inventory_number="QA-TRIM-INV-001",
            correlation_id=uuid4(),
        )
    assert BookCopy.objects.filter(inventory_number="QA-TRIM-INV-001").count() == 1
