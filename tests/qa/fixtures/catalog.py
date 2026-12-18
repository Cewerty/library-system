from __future__ import annotations

import itertools
from dataclasses import dataclass
from datetime import datetime

from catalog.models import Author, Book, BookCopy, Category

_counter = itertools.count(1)


@dataclass(frozen=True, slots=True)
class QaCopies:
    ok: BookCopy
    damaged: BookCopy
    lost: BookCopy
    written_off: BookCopy
    archived: BookCopy


@dataclass(frozen=True, slots=True)
class QaCatalog:
    category: Category
    archived_category: Category
    author: Author
    second_author: Author
    third_author: Author
    archived_author: Author
    book_without_authors: Book
    book_with_authors: Book
    book_with_archived_links: Book
    duplicate_isbn_first: Book
    duplicate_isbn_second: Book
    book_for_copies: Book
    archived_book: Book
    copies: QaCopies

    @property
    def by_code(self) -> dict[str, Author | Category]:
        return {"AA": self.archived_author, "KA": self.archived_category}


def create_catalog(*, now: datetime, prefix: str = "QA") -> QaCatalog:
    """Create independent catalog data covering INV-04/12/13/17/23 states."""

    number = next(_counter)

    category = Category.objects.create(name=f"{prefix} Category {number}")
    archived_category = Category.objects.create(
        name=f"{prefix} Archived Category {number}",
        archived_at=now,
    )
    author = Author.objects.create(name=f"{prefix} Author {number}")
    second_author = Author.objects.create(name=f"{prefix} Author B {number}")
    third_author = Author.objects.create(name=f"{prefix} Author C {number}")
    archived_author = Author.objects.create(
        name=f"{prefix} Archived Author {number}",
        archived_at=now,
    )

    book_without_authors = Book.objects.create(
        title=f"{prefix} Book Without Authors {number}",
        category=category,
        isbn="",
    )
    book_with_authors = Book.objects.create(
        title=f"{prefix} Book With Authors {number}",
        category=category,
        isbn="",
    )
    book_with_authors.authors.add(author, second_author, third_author)

    # Existing non-archived book keeps historical links to archived AA/KA.
    book_with_archived_links = Book.objects.create(
        title=f"{prefix} Book With Archived Links {number}",
        category=archived_category,
        isbn="",
    )
    book_with_archived_links.authors.add(archived_author, author)

    isbn = f"{prefix}-ISBN-DUPLICATE-{number}"
    duplicate_isbn_first = Book.objects.create(
        title=f"{prefix} Duplicate ISBN First {number}",
        category=category,
        isbn=isbn,
    )
    duplicate_isbn_second = Book.objects.create(
        title=f"{prefix} Duplicate ISBN Second {number}",
        category=category,
        isbn=isbn,
    )

    book_for_copies = Book.objects.create(
        title=f"{prefix} Book For Copies {number}",
        category=category,
        isbn="",
    )
    book_for_copies.authors.add(author)

    archived_book = Book.objects.create(
        title=f"{prefix} Archived Book {number}",
        category=category,
        isbn="",
        archived_at=now,
    )

    copy_prefix = f"{prefix}-COPY-{number}"
    copies = QaCopies(
        ok=BookCopy.objects.create(
            book=book_for_copies,
            inventory_number=f"{copy_prefix}-OK",
            status=BookCopy.Status.OK,
        ),
        damaged=BookCopy.objects.create(
            book=book_for_copies,
            inventory_number=f"{copy_prefix}-DAMAGED",
            status=BookCopy.Status.DAMAGED,
        ),
        lost=BookCopy.objects.create(
            book=book_for_copies,
            inventory_number=f"{copy_prefix}-LOST",
            status=BookCopy.Status.LOST,
        ),
        written_off=BookCopy.objects.create(
            book=book_for_copies,
            inventory_number=f"{copy_prefix}-WRITTEN-OFF",
            status=BookCopy.Status.WRITTEN_OFF,
        ),
        archived=BookCopy.objects.create(
            book=book_for_copies,
            inventory_number=f"{copy_prefix}-ARCHIVED",
            status=BookCopy.Status.OK,
            archived_at=now,
        ),
    )

    return QaCatalog(
        category=category,
        archived_category=archived_category,
        author=author,
        second_author=second_author,
        third_author=third_author,
        archived_author=archived_author,
        book_without_authors=book_without_authors,
        book_with_authors=book_with_authors,
        book_with_archived_links=book_with_archived_links,
        duplicate_isbn_first=duplicate_isbn_first,
        duplicate_isbn_second=duplicate_isbn_second,
        book_for_copies=book_for_copies,
        archived_book=archived_book,
        copies=copies,
    )
