from __future__ import annotations

import json
from io import StringIO

import pytest
from django.core.management import call_command

from accounts.models import User
from catalog.management.commands.seed_starter_books import STARTER_BOOKS
from catalog.models import Author, Book, BookCopy, Category
from circulation.models import Loan

pytestmark = pytest.mark.django_db


def test_seed_starter_books_is_idempotent_and_creates_no_users_or_loans() -> None:
    expected_books = len(STARTER_BOOKS)
    expected_copies = sum(spec.copies for spec in STARTER_BOOKS)
    expected_categories = len({spec.category for spec in STARTER_BOOKS})
    expected_authors = len({author for spec in STARTER_BOOKS for author in spec.authors})

    out1 = StringIO()
    call_command("seed_starter_books", stdout=out1)
    first = json.loads(out1.getvalue())

    assert first["event"] == "seed_starter_books"
    assert first["status"] == "ok"
    assert first["created_books"] == expected_books
    assert first["created_copies"] == expected_copies
    assert first["created_categories"] == expected_categories
    assert first["created_authors"] == expected_authors
    assert Book.objects.count() == expected_books
    assert BookCopy.objects.count() == expected_copies
    assert Category.objects.count() == expected_categories
    assert Author.objects.count() == expected_authors
    assert User.objects.count() == 0
    assert Loan.objects.count() == 0

    out2 = StringIO()
    call_command("seed_starter_books", stdout=out2)
    second = json.loads(out2.getvalue())

    assert second["created_books"] == 0
    assert second["created_copies"] == 0
    assert second["created_categories"] == 0
    assert second["created_authors"] == 0
    assert second["total_books"] == expected_books
    assert second["total_copies"] == expected_copies
