# ruff: noqa: RUF001
from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from urllib.parse import parse_qs

import pytest
from django.db import DatabaseError
from django.test import Client

from catalog import queries as catalog_queries
from catalog.queries import CatalogBookView, CategoryRef
from web import catalog_views
from web.catalog_views import (
    BookCard,
    build_book_cards,
    build_canonical_path,
    build_preserved_query,
    build_retry_url,
    parse_catalog_filters,
    parse_page_number,
)

pytestmark = [pytest.mark.unit, pytest.mark.urls("tests.feat02.urls")]


def _book_view(
    book_id: int, *, title: str | None = None, archived: bool = False
) -> CatalogBookView:
    return CatalogBookView(
        book_id=book_id,
        title=title or f"Книга {book_id}",
        author_names=("Автор Один", "Автор Два") if book_id % 2 == 0 else (),
        category_id=1,
        category_name="Категория",
        isbn="ISBN-1" if book_id % 2 == 0 else "",
        archived_at=datetime(2026, 12, 16, tzinfo=UTC) if archived else None,
    )


def _categories_one() -> tuple[CategoryRef, ...]:
    return (CategoryRef(category_id=1, name="Информатика"),)


def _categories_empty() -> tuple[CategoryRef, ...]:
    return ()


def _search_two_one(*, q: str, category_id: int | None, include_archived: bool) -> list[int]:
    del q, category_id, include_archived
    return [2, 1]


def _search_empty(*, q: str, category_id: int | None, include_archived: bool) -> list[int]:
    del q, category_id, include_archived
    return []


def _get_books_all(book_ids: Sequence[int], *, include_archived: bool) -> list[CatalogBookView]:
    del include_archived
    return [_book_view(1), _book_view(2, archived=True)] if book_ids else []


def _get_books_empty(book_ids: Sequence[int], *, include_archived: bool) -> list[CatalogBookView]:
    del book_ids, include_archived
    return []


def _counts_two_zero(book_ids: Sequence[int]) -> dict[int, int]:
    del book_ids
    return {1: 2, 2: 0}


def _counts_one_zero(book_ids: Sequence[int]) -> dict[int, int]:
    del book_ids
    return {1: 0}


def _counts_empty(book_ids: Sequence[int]) -> dict[int, int]:
    del book_ids
    return {}


def _permission_true(user: object) -> bool:
    del user
    return True


def test_helper_parsers_and_query_builders() -> None:
    assert catalog_queries.normalize_search_query("  запрос  ") == "запрос"
    assert catalog_queries.normalize_search_query(None) == ""
    assert parse_page_number(" 2 ") == 2
    assert parse_page_number("0") == 1
    assert parse_page_number("-5") == 1
    assert parse_page_number("abc") == 1
    assert parse_page_number(True) == 1
    assert parse_page_number(3) == 3
    assert parse_page_number(None) == 1

    filters = parse_catalog_filters(
        {
            "q": "  автор ",
            "category": "2",
            "available": "yes",
            "archived": "on",
            "page": "3",
        },
        can_view_archived=False,
        category_ids={1, 2},
    )
    assert filters.q == "автор"
    assert filters.selected_category_id == 2
    assert filters.category_invalid is False
    assert filters.available_only is True
    assert filters.archived_requested is True
    assert filters.include_archived is False
    assert filters.has_filters is True
    assert filters.page_number == 3

    staff_filters = parse_catalog_filters(
        {"category": "bad", "available": "false", "include_archived": True},
        can_view_archived=True,
        category_ids={1},
    )
    assert staff_filters.category_invalid is True
    assert staff_filters.available_only is False
    assert staff_filters.include_archived is True
    assert staff_filters.has_filters is True
    assert staff_filters.selected_category_id is None

    empty_filters = parse_catalog_filters({}, can_view_archived=True, category_ids={1})
    assert empty_filters.has_filters is False
    assert empty_filters.category_invalid is False
    assert build_preserved_query(empty_filters) == ""
    assert build_retry_url(empty_filters) == "?"
    assert build_canonical_path(empty_filters) == "/catalog/"

    filtered_for_query = parse_catalog_filters(
        {
            "q": "слово",
            "category": "1",
            "available": "1",
            "archived": "1",
            "page": "4",
        },
        can_view_archived=True,
        category_ids={1},
    )
    assert build_canonical_path(filtered_for_query).startswith("/catalog/?")
    assert "page=4" in build_canonical_path(filtered_for_query)
    query = build_preserved_query(filtered_for_query)
    pairs = parse_qs(query)
    assert pairs["q"] == ["слово"]
    assert pairs["category"] == ["1"]
    assert pairs["available"] == ["1"]
    assert pairs["archived"] == ["1"]
    assert "page" not in pairs
    retry = build_retry_url(
        parse_catalog_filters(
            {"q": "слово", "page": "4"},
            can_view_archived=True,
            category_ids={1},
        )
    )
    assert "page=4" in retry

    cards = build_book_cards(
        [1, 2],
        [_book_view(2, archived=True), _book_view(1)],
        {1: 2},
    )
    assert [card.book_id for card in cards] == [1, 2]
    assert cards[0].available_count == 2
    assert cards[0].is_archived is False
    assert cards[1].available_count == 0
    assert cards[1].is_archived is True
    assert isinstance(cards[0], BookCard)


def test_catalog_list_view_mocked_full_and_partial(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(catalog_queries, "public_categories", _categories_one)
    monkeypatch.setattr(catalog_queries, "search_book_ids", _search_two_one)
    monkeypatch.setattr(catalog_queries, "get_books_by_ids", _get_books_all)
    monkeypatch.setattr(catalog_views, "available_counts", _counts_two_zero)

    full = client.get("/catalog/", {"q": "  книга ", "category": "1"})
    assert full.status_code == 200
    html = full.content.decode()
    assert "<!DOCTYPE html>" in html
    assert "Найдено книг: 2" in html
    assert "Доступно: 2 экз." in html
    assert "Нет в наличии" in html
    assert "HX-Request" in full.headers["Vary"]
    assert 'data-autofocus="true"' not in html

    partial = client.get(
        "/catalog/",
        {"q": "книга", "available": "1"},
        HTTP_HX_REQUEST="true",
    )
    assert partial.status_code == 200
    partial_html = partial.content.decode()
    assert "<!DOCTYPE html>" not in partial_html
    assert 'data-autofocus="true"' in partial_html
    assert 'data-form-feedback-target="status"' in partial_html
    assert "Найдено книг: 1" in partial_html


def test_catalog_list_view_empty_invalid_category_and_errors(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(catalog_queries, "public_categories", _categories_empty)
    monkeypatch.setattr(catalog_queries, "search_book_ids", _search_empty)
    monkeypatch.setattr(catalog_queries, "get_books_by_ids", _get_books_empty)
    monkeypatch.setattr(catalog_views, "available_counts", _counts_empty)

    empty = client.get("/catalog/", HTTP_HX_REQUEST="true")
    assert empty.status_code == 200
    assert "Каталог пока пуст" in empty.content.decode()
    assert 'data-autofocus="true"' in empty.content.decode()

    def fail_search(*, q: str, category_id: int | None, include_archived: bool) -> list[int]:
        del q, category_id, include_archived
        raise AssertionError("search must not run for an invalid category")

    monkeypatch.setattr(catalog_queries, "search_book_ids", fail_search)
    invalid = client.get(
        "/catalog/",
        {"category": "unknown"},
        HTTP_HX_REQUEST="true",
    )
    assert invalid.status_code == 200
    invalid_html = invalid.content.decode()
    assert "Ничего не найдено" in invalid_html
    assert "некорректно" in invalid_html

    def fail_db(*, q: str, category_id: int | None, include_archived: bool) -> list[int]:
        del q, category_id, include_archived
        raise DatabaseError("db down")

    monkeypatch.setattr(catalog_queries, "search_book_ids", fail_db)
    error = client.get("/catalog/", {"q": "книга"})
    assert error.status_code == 200
    assert "Не удалось загрузить каталог" in error.content.decode()
    assert "Повторить" in error.content.decode()


def test_catalog_staff_archived_branch_and_prepare_queries(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: dict[str, object] = {}
    monkeypatch.setattr(catalog_views, "user_can_manage_catalog", _permission_true)
    monkeypatch.setattr(catalog_queries, "public_categories", _categories_one)

    def search(*, q: str, category_id: int | None, include_archived: bool) -> list[int]:
        calls["search"] = {
            "q": q,
            "category_id": category_id,
            "include_archived": include_archived,
        }
        return [1]

    def get_books(book_ids: Sequence[int], *, include_archived: bool) -> list[CatalogBookView]:
        calls["get_books"] = {
            "book_ids": list(book_ids),
            "include_archived": include_archived,
        }
        return [_book_view(1, archived=True)]

    monkeypatch.setattr(catalog_queries, "search_book_ids", search)
    monkeypatch.setattr(catalog_queries, "get_books_by_ids", get_books)
    monkeypatch.setattr(catalog_views, "available_counts", _counts_one_zero)

    response = client.get("/catalog/", {"archived": "1"})
    assert response.status_code == 200
    html = response.content.decode()
    assert "Показать архивные книги" in html
    assert "checked" in html
    assert "В архиве" in html
    assert calls["search"] == {
        "q": "",
        "category_id": None,
        "include_archived": True,
    }
    assert calls["get_books"] == {
        "book_ids": [1],
        "include_archived": True,
    }


def test_detail_view_mocked_states(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def get_one(book_ids: Sequence[int], *, include_archived: bool) -> list[CatalogBookView]:
        del include_archived
        return [_book_view(int(book_ids[0]))]

    def count_three(book_id: int) -> int:
        del book_id
        return 3

    monkeypatch.setattr(catalog_queries, "get_books_by_ids", get_one)
    monkeypatch.setattr(catalog_views, "available_count", count_three)
    response = client.get("/catalog/1/")
    assert response.status_code == 200
    html = response.content.decode()
    assert "Книга 1" in html
    assert "Доступно: 3 экз." in html
    assert "ISBN не указан" in html
    assert "Авторы не указаны" in html
    assert "HX-Request" in response.headers["Vary"]

    staff_calls: dict[str, object] = {}
    monkeypatch.setattr(catalog_views, "user_can_manage_catalog", _permission_true)

    def get_staff(book_ids: Sequence[int], *, include_archived: bool) -> list[CatalogBookView]:
        staff_calls["include_archived"] = include_archived
        return [_book_view(int(book_ids[0]), archived=True)]

    monkeypatch.setattr(catalog_queries, "get_books_by_ids", get_staff)
    staff_response = client.get("/catalog/1/")
    assert staff_response.status_code == 200
    assert staff_calls["include_archived"] is True

    monkeypatch.setattr(catalog_queries, "get_books_by_ids", _get_books_empty)
    missing = client.get("/catalog/999/")
    assert missing.status_code == 404
    assert "Страница не найдена" in missing.content.decode()

    def fail_queries(book_ids: Sequence[int], *, include_archived: bool) -> list[CatalogBookView]:
        del book_ids, include_archived
        raise DatabaseError("db down")

    monkeypatch.setattr(catalog_queries, "get_books_by_ids", fail_queries)
    unavailable = client.get("/catalog/1/")
    assert unavailable.status_code == 503
    assert "Сервис временно недоступен" in unavailable.content.decode()


def test_detail_permission_db_error_is_handled(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_permission(user: object) -> bool:
        del user
        raise DatabaseError("permission db failure")

    def fail_queries(book_ids: Sequence[int], *, include_archived: bool) -> list[CatalogBookView]:
        del book_ids, include_archived
        raise DatabaseError("detail db failure")

    monkeypatch.setattr(catalog_views, "user_can_manage_catalog", fail_permission)
    monkeypatch.setattr(catalog_queries, "get_books_by_ids", fail_queries)
    response = client.get("/catalog/1/")
    assert response.status_code == 503


def test_catalog_list_permission_db_error_is_handled(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_permission(user: object) -> bool:
        del user
        raise DatabaseError("permission db failure")

    monkeypatch.setattr(catalog_views, "user_can_manage_catalog", fail_permission)
    monkeypatch.setattr(catalog_queries, "public_categories", _categories_empty)
    monkeypatch.setattr(catalog_queries, "search_book_ids", _search_empty)

    response = client.get("/catalog/")
    assert response.status_code == 200
    assert "Каталог пока пуст" in response.content.decode()


def test_build_book_cards_handles_missing_and_unknown_available() -> None:
    cards = build_book_cards([1, 2, 3], [_book_view(2)], {})
    assert [card.book_id for card in cards] == [2]
    assert cards[0].available_count == 0
