from __future__ import annotations

import itertools
from datetime import date, datetime, timedelta
from functools import lru_cache
from uuid import UUID, uuid4

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.utils import timezone

from accounts.models import User, UserRole
from catalog.models import Author, Book, BookCopy, Category
from circulation.models import Loan, ReturnIdempotencyRecord

_counter = itertools.count(1)

SYNTHETIC_PASSWORD = "synthetic-test-password-2026"


@lru_cache(maxsize=64)
def _cached_password_hash(password: str, hashers: tuple[str, ...]) -> str:
    del hashers
    return make_password(password)


def cached_password_hash(password: str) -> str:
    """Return a real configured-hasher digest cached per password and hasher config."""
    return _cached_password_hash(password, tuple(settings.PASSWORD_HASHERS))


def make_user(
    *,
    username: str | None = None,
    password: str = SYNTHETIC_PASSWORD,
    first_name: str = "Анна",
    last_name: str = "Соколова",
    patronymic: str = "",
    faculty: str = "Прикладная математика",
    group: str = "ПМ-24-1",
    is_active: bool = True,
    is_staff: bool = False,
    role: str | None = "reader",
    auth_version: int = 0,
) -> User:
    number = next(_counter)
    user = User(
        username=username or f"synthetic_reader_{number}",
        first_name=first_name,
        last_name=last_name,
        patronymic=patronymic,
        faculty=faculty,
        group=group,
        is_active=is_active,
        is_staff=is_staff,
        auth_version=auth_version,
        password=cached_password_hash(password),
    )
    user.save()
    if role is not None:
        UserRole.objects.create(user=user, role=role)
    return user


def make_author(name: str | None = None) -> Author:
    number = next(_counter)
    return Author.objects.create(name=name or f"Автор {number}")


def make_category(name: str | None = None) -> Category:
    number = next(_counter)
    return Category.objects.create(name=name or f"Категория {number}")


def make_book(
    *,
    title: str | None = None,
    category: Category | None = None,
    isbn: str = "",
    authors: list[Author] | None = None,
) -> Book:
    number = next(_counter)
    book = Book.objects.create(
        title=title or f"Синтетическая книга {number}",
        category=category or make_category(),
        isbn=isbn,
    )
    if authors:
        book.authors.add(*authors)
    return book


def make_book_copy(
    *,
    book: Book | None = None,
    inventory_number: str | None = None,
    status: str = BookCopy.Status.OK,
    archived_at: datetime | None = None,
) -> BookCopy:
    number = next(_counter)
    return BookCopy.objects.create(
        book=book or make_book(),
        inventory_number=inventory_number or f"SYN-{number:05d}",
        status=status,
        archived_at=archived_at,
    )


def make_loan(
    *,
    copy: BookCopy | None = None,
    reader: User | None = None,
    issued_at: datetime | None = None,
    due_date: date | None = None,
    status: str = Loan.Status.ACTIVE,
    closed_at: datetime | None = None,
    cancellation_reason: str | None = None,
) -> Loan:
    copy = copy or make_book_copy()
    reader = reader or make_user()
    if issued_at is not None:
        issued = issued_at
    elif closed_at is not None:
        issued = closed_at - timedelta(hours=1)
    else:
        issued = timezone.now()
    return Loan.objects.create(
        copy=copy,
        reader=reader,
        issued_at=issued,
        due_date=due_date or (issued.astimezone().date() + timedelta(days=14)),
        status=status,
        closed_at=closed_at,
        cancellation_reason=cancellation_reason,
    )


def make_return_record(
    *,
    actor: User | None = None,
    loan: Loan | None = None,
    key: UUID | None = None,
    copy_status: str = "OK",
    closed_at: datetime | None = None,
) -> ReturnIdempotencyRecord:
    actor = actor or make_user(role="librarian")
    loan = loan or make_loan(
        status=Loan.Status.RETURNED,
        closed_at=timezone.now(),
    )
    return ReturnIdempotencyRecord.objects.create(
        actor=actor,
        loan=loan,
        key=key or uuid4(),
        copy_status=copy_status,
        closed_at=closed_at or timezone.now(),
    )
