from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from django.core.paginator import Page, Paginator
from django.db import DatabaseError
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.views.decorators.http import require_GET

from accounts.access import get_request_jwt_user
from catalog import queries as catalog_queries
from catalog.permissions import user_can_manage_catalog
from catalog.queries import CatalogBookView, CategoryRef
from circulation.queries import available_count, available_counts

logger = logging.getLogger(__name__)

CATALOG_PAGE_SIZE = 12
_TRUE_VALUES = frozenset({"1", "true", "on", "yes"})


@dataclass(frozen=True, slots=True)
class CatalogFilters:
    q: str
    raw_category: str
    selected_category_id: int | None
    category_invalid: bool
    available_only: bool
    archived_requested: bool
    include_archived: bool
    has_filters: bool
    page_number: int


@dataclass(frozen=True, slots=True)
class BookCard:
    book_id: int
    title: str
    author_names: tuple[str, ...]
    category_name: str
    isbn: str
    available_count: int
    is_archived: bool


def _is_truthy(raw: object) -> bool:
    if isinstance(raw, bool):
        return raw
    if not isinstance(raw, str):
        return False
    return raw.strip().lower() in _TRUE_VALUES


def parse_page_number(raw: object) -> int:
    if isinstance(raw, bool):
        return 1
    if isinstance(raw, int):
        return raw if raw >= 1 else 1
    if isinstance(raw, str):
        try:
            parsed = int(raw.strip())
        except ValueError:
            return 1
        return parsed if parsed >= 1 else 1
    return 1


def parse_catalog_filters(
    params: Mapping[str, object],
    *,
    can_view_archived: bool,
    category_ids: Collection[int],
) -> CatalogFilters:
    q = catalog_queries.normalize_search_query(params.get("q", ""))
    category_raw_value = params.get("category", "")
    raw_category = category_raw_value.strip() if isinstance(category_raw_value, str) else ""
    selected_category_id: int | None = None
    category_invalid = False
    if raw_category:
        try:
            parsed_category = int(raw_category)
        except ValueError:
            category_invalid = True
        else:
            if parsed_category in category_ids:
                selected_category_id = parsed_category
            else:
                category_invalid = True
    available_only = _is_truthy(params.get("available", ""))
    archived_raw = params.get("archived", params.get("include_archived", ""))
    archived_requested = _is_truthy(archived_raw)
    include_archived = can_view_archived and archived_requested
    has_filters = bool(q) or bool(raw_category) or available_only or include_archived
    return CatalogFilters(
        q=q,
        raw_category=raw_category,
        selected_category_id=selected_category_id,
        category_invalid=category_invalid,
        available_only=available_only,
        archived_requested=archived_requested,
        include_archived=include_archived,
        has_filters=has_filters,
        page_number=parse_page_number(params.get("page", "")),
    )


def _query_pairs(filters: CatalogFilters, *, include_page: bool) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    if filters.q:
        pairs.append(("q", filters.q))
    if filters.raw_category:
        pairs.append(("category", filters.raw_category))
    if filters.available_only:
        pairs.append(("available", "1"))
    if filters.include_archived:
        pairs.append(("archived", "1"))
    if include_page and filters.page_number > 1:
        pairs.append(("page", str(filters.page_number)))
    return pairs


def build_preserved_query(filters: CatalogFilters) -> str:
    return urlencode(_query_pairs(filters, include_page=False))


def build_retry_url(filters: CatalogFilters) -> str:
    query = urlencode(_query_pairs(filters, include_page=True))
    return f"?{query}" if query else "?"


def build_canonical_path(filters: CatalogFilters) -> str:
    query = urlencode(_query_pairs(filters, include_page=True))
    base_path = reverse("catalog:list")
    return f"{base_path}?{query}" if query else base_path


def build_book_cards(
    page_ids: Sequence[int],
    books: Sequence[CatalogBookView],
    available_by_book: Mapping[int, int],
) -> list[BookCard]:
    by_id = {book.book_id: book for book in books}
    cards: list[BookCard] = []
    for book_id in page_ids:
        book = by_id.get(book_id)
        if book is None:
            continue
        cards.append(
            BookCard(
                book_id=book.book_id,
                title=book.title,
                author_names=book.author_names,
                category_name=book.category_name,
                isbn=book.isbn,
                available_count=int(available_by_book.get(book_id, 0)),
                is_archived=book.archived_at is not None,
            )
        )
    return cards


def _is_htmx(request: HttpRequest) -> bool:
    return bool(getattr(request, "htmx", False))


def _render_catalog(
    request: HttpRequest,
    context: dict[str, Any],
) -> HttpResponse:
    template_name = (
        "catalog/partials/_results.html" if _is_htmx(request) else "catalog/book_list.html"
    )
    response = render(request, template_name, context)
    patch_vary_headers(response, ["HX-Request"])
    return response


def _base_context(
    *,
    filters: CatalogFilters,
    categories: Sequence[CategoryRef],
    can_view_archived: bool,
    autofocus: bool,
) -> dict[str, Any]:
    return {
        "autofocus": autofocus,
        "q": filters.q,
        "raw_category": filters.raw_category,
        "selected_category_id": filters.selected_category_id,
        "category_invalid": filters.category_invalid,
        "available_only": filters.available_only,
        "include_archived": filters.include_archived,
        "archived_requested": filters.archived_requested,
        "has_filters": filters.has_filters,
        "can_view_archived": can_view_archived,
        "categories": categories,
        "preserved_query": build_preserved_query(filters),
        "retry_url": build_retry_url(filters),
    }


def _jwt_can_manage_catalog(request: HttpRequest) -> bool:
    """Public catalog routes accept only JWT identity (ADR-0002/0011)."""

    try:
        return user_can_manage_catalog(get_request_jwt_user(request))
    except DatabaseError:
        logger.warning("Catalog permission check failed", exc_info=True)
        return False


@require_GET
def catalog_list_view(request: HttpRequest) -> HttpResponse:
    autofocus = _is_htmx(request)
    can_view_archived = _jwt_can_manage_catalog(request)
    categories: tuple[CategoryRef, ...] = ()
    error = False
    books: list[BookCard] = []
    total = 0
    page_obj: Page[int] | None = None
    page_start = 0
    page_end = 0
    filters = parse_catalog_filters(
        request.GET,
        can_view_archived=can_view_archived,
        category_ids=frozenset(),
    )
    try:
        categories = catalog_queries.public_categories()
        filters = parse_catalog_filters(
            request.GET,
            can_view_archived=can_view_archived,
            category_ids={category.category_id for category in categories},
        )
        book_ids: list[int] = []
        if not filters.category_invalid:
            book_ids = catalog_queries.search_book_ids(
                q=filters.q,
                category_id=filters.selected_category_id,
                include_archived=filters.include_archived,
            )
        available_by_book: Mapping[int, int] = {}
        if filters.available_only and book_ids:
            available_by_book = available_counts(book_ids)
            book_ids = [book_id for book_id in book_ids if available_by_book.get(book_id, 0) > 0]
        paginator = Paginator(book_ids, CATALOG_PAGE_SIZE)
        page_obj = paginator.get_page(filters.page_number)
        page_ids = [int(book_id) for book_id in page_obj.object_list]
        total = paginator.count
        if not filters.available_only:
            available_by_book = available_counts(page_ids) if page_ids else {}
        book_views = catalog_queries.get_books_by_ids(
            page_ids,
            include_archived=filters.include_archived,
        )
        books = build_book_cards(page_ids, book_views, available_by_book)
        page_start = page_obj.start_index() if total else 0
        page_end = page_obj.end_index() if total else 0
    except DatabaseError:
        logger.warning("Public catalog query failed", exc_info=True)
        error = True
        books = []
        total = 0
        page_obj = None
        page_start = 0
        page_end = 0

    context = _base_context(
        filters=filters,
        categories=categories,
        can_view_archived=can_view_archived,
        autofocus=autofocus,
    )
    context.update(
        {
            "catalog_error": error,
            "books": books,
            "total": total,
            "page_obj": page_obj,
            "page_start": page_start,
            "page_end": page_end,
        }
    )
    response = _render_catalog(request, context)
    if autofocus:
        response["HX-Push-Url"] = build_canonical_path(filters)
    return response


@require_GET
def book_detail_view(request: HttpRequest, book_id: int) -> HttpResponse:
    can_view_archived = _jwt_can_manage_catalog(request)
    try:
        book_views = catalog_queries.get_books_by_ids(
            [book_id],
            include_archived=can_view_archived,
        )
        if not book_views:
            raise Http404("Книга не найдена.")
        book = book_views[0]
        count = available_count(book.book_id)
    except DatabaseError:
        logger.warning("Public book detail query failed", exc_info=True)
        response = render(request, "503.html", status=503)
        patch_vary_headers(response, ["HX-Request"])
        return response
    response = render(
        request,
        "catalog/book_detail.html",
        {
            "book": book,
            "available_count": count,
            "is_archived": book.archived_at is not None,
        },
    )
    patch_vary_headers(response, ["HX-Request"])
    return response
