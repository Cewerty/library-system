from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from django.db.models import Exists, OuterRef, Prefetch, Q, QuerySet
from django.db.models.functions import Collate

from catalog.models import Author, Book, Category

_ICU_COLLATION = "und-x-icu"


@dataclass(frozen=True, slots=True)
class CategoryRef:
    category_id: int
    name: str


@dataclass(frozen=True, slots=True)
class CatalogBookView:
    book_id: int
    title: str
    author_names: tuple[str, ...]
    category_id: int
    category_name: str
    isbn: str
    archived_at: datetime | None


def normalize_search_query(raw: object) -> str:
    """Trim the search query; no artificial length limit (ADR-0019)."""

    if not isinstance(raw, str):
        return ""
    return raw.strip()


def public_categories() -> tuple[CategoryRef, ...]:
    """Non-archived categories for the public filter selector."""

    rows = Category.objects.filter(archived_at__isnull=True).order_by("name", "id")
    return tuple(CategoryRef(category_id=int(category.pk), name=category.name) for category in rows)


def _base_books_queryset(*, include_archived: bool) -> QuerySet[Book]:
    books = Book.objects.all()
    if not include_archived:
        books = books.filter(archived_at__isnull=True)
    return books


def search_book_ids(
    *,
    q: str,
    category_id: int | None,
    include_archived: bool,
) -> list[int]:
    """Return matching book IDs in stable title/id order.

    The query is a case-insensitive substring match over title or any linked
    author name. Availability is intentionally not part of this module: web
    composition applies circulation.queries.available_counts before pagination.
    """

    books = _base_books_queryset(include_archived=include_archived)
    if category_id is not None:
        books = books.filter(category_id=category_id)
    if q:
        # ``~*`` with an explicit ICU collation performs Unicode
        # case-insensitive matching independently of the database collation,
        # unlike UPPER/LOWER based ``icontains`` under C locale.
        pattern = re.escape(q)
        author_match = Author.objects.alias(_name_ci=Collate("name", _ICU_COLLATION)).filter(
            books=OuterRef("pk"), _name_ci__iregex=pattern
        )
        books = (
            books.alias(_title_ci=Collate("title", _ICU_COLLATION))
            .annotate(_author_match=Exists(author_match))
            .filter(Q(_title_ci__iregex=pattern) | Q(_author_match=True))
        )
    return list(books.order_by("title", "id").values_list("id", flat=True))


def get_books_by_ids(book_ids: Sequence[int], *, include_archived: bool) -> list[CatalogBookView]:
    """Fetch page books with authors/category in a bounded number of queries."""

    ordered_ids = list(dict.fromkeys(int(book_id) for book_id in book_ids))
    if not ordered_ids:
        return []
    books = (
        _base_books_queryset(include_archived=include_archived)
        .filter(pk__in=ordered_ids)
        .select_related("category")
        .prefetch_related(
            Prefetch(
                "authors",
                queryset=Author.objects.order_by("name", "id"),
            )
        )
    )
    by_id = {int(book.pk): book for book in books}
    result: list[CatalogBookView] = []
    for book_id in ordered_ids:
        book = by_id.get(book_id)
        if book is None:
            continue
        author_names = tuple(author.name for author in book.authors.all())
        result.append(
            CatalogBookView(
                book_id=int(book.pk),
                title=book.title,
                author_names=author_names,
                category_id=int(book.category_id),
                category_name=book.category.name,
                isbn=book.isbn,
                archived_at=book.archived_at,
            )
        )
    return result
