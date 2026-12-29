from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from django.contrib.postgres.search import (
    SearchQuery,
    SearchRank,
    SearchVector,
    TrigramWordSimilarity,
)
from django.db.models import (
    Case,
    Exists,
    Expression,
    F,
    FloatField,
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    Value,
    When,
)
from django.db.models.functions import Collate, Greatest

from catalog.models import Author, Book, Category

_ICU_COLLATION = "und-x-icu"
_FTS_CONFIG = "russian_nostop"
_TRGM_MIN_LEN = 4
_TRGM_MAX_LEN = 64
_TRGM_WORD_SIMILARITY_THRESHOLD = 0.35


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
    """Return matching book IDs ordered by relevance when searching, else title/id.

    Combines three PostgreSQL signals over title and linked author names
    (ADR-0022):
    - exact Unicode case-insensitive substring (ICU ``~*``), preserving full
      SPEC compatibility and punctuation queries;
    - Russian morphological full-text search (``to_tsvector('russian', ...)``);
    - trigram word similarity (``pg_trgm``) for typo tolerance when
      ``4 <= len(q) <= 128``.

    Availability is intentionally not part of this module: web composition
    applies ``circulation.queries.available_counts`` before pagination.
    """

    books = _base_books_queryset(include_archived=include_archived)
    if category_id is not None:
        books = books.filter(category_id=category_id)
    if q:
        pattern = re.escape(q)
        search_query = SearchQuery(q, config=_FTS_CONFIG, search_type="plain")
        title_vector = SearchVector("title", config=_FTS_CONFIG)
        author_vector = SearchVector("name", config=_FTS_CONFIG)
        use_trgm = " " not in q and _TRGM_MIN_LEN <= len(q) <= _TRGM_MAX_LEN

        author_exact_match = Exists(
            Author.objects.alias(_name_ci=Collate("name", _ICU_COLLATION)).filter(
                books=OuterRef("pk"),
                _name_ci__iregex=pattern,
            )
        )
        author_fts_match = Exists(
            Author.objects.alias(_author_fts=author_vector).filter(
                books=OuterRef("pk"),
                _author_fts=search_query,
            )
        )

        book_annotations: dict[str, Expression] = {
            "_title_ci": Collate("title", _ICU_COLLATION),
            "_title_fts": title_vector,
            "_fts_rank": SearchRank(title_vector, search_query, cover_density=True),
        }
        book_filter = (
            Q(_title_ci__iregex=pattern)
            | Q(_title_fts=search_query)
            | Q(_author_exact_match=True)
            | Q(_author_fts_match=True)
        )
        extra_annotations: dict[str, Exists] = {
            "_author_exact_match": author_exact_match,
            "_author_fts_match": author_fts_match,
        }

        if use_trgm:
            book_annotations["_title_trgm"] = TrigramWordSimilarity(q, "title")
            extra_annotations["_author_trgm_match"] = Exists(
                Author.objects.alias(_author_trgm=TrigramWordSimilarity(q, "name")).filter(
                    books=OuterRef("pk"),
                    _author_trgm__gte=_TRGM_WORD_SIMILARITY_THRESHOLD,
                )
            )
            book_filter |= Q(_title_trgm__gte=_TRGM_WORD_SIMILARITY_THRESHOLD) | Q(
                _author_trgm_match=True
            )

        exact_score = Case(
            When(
                Q(_title_ci__iregex=pattern) | Q(_author_exact_match=True),
                then=Value(100.0),
            ),
            default=Value(0.0),
            output_field=FloatField(),
        )
        fts_score = Case(
            When(
                Q(_title_fts=search_query) | Q(_author_fts_match=True),
                then=Value(20.0) + F("_fts_rank") * Value(10.0),
            ),
            default=Value(0.0),
            output_field=FloatField(),
        )
        trgm_score: Expression = (
            Greatest(F("_title_trgm"), Value(0.0)) * Value(5.0)
            if use_trgm
            else Value(0.0, output_field=FloatField())
        )
        relevance = exact_score + fts_score + trgm_score

        books = (
            books.alias(**book_annotations)
            .annotate(**extra_annotations)
            .filter(book_filter)
            .annotate(_relevance=relevance)
            .order_by("-_relevance", "title", "id")
        )
        return list(books.values_list("id", flat=True))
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
