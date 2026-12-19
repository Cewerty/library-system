# ruff: noqa: RUF001
"""Seed deterministic synthetic demo data into the local development database.

Run inside the dev Compose app container (source is mounted at /app):
    docker compose exec -T app python scripts/seed_demo.py

Or from the host/CI with the dev database env:
    just demo-seed

The script refuses production/test/QA databases, is idempotent, and uses only
synthetic credentials documented in docs/DEMO-SCENARIO.md.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from uuid import uuid4

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection  # noqa: E402

from accounts.models import User, UserRole  # noqa: E402
from accounts.services import DjangoUserAccessService, register_user  # noqa: E402
from catalog.models import Author, Book, BookCopy, Category  # noqa: E402
from circulation.models import Loan  # noqa: E402
from circulation.queries import default_due_date  # noqa: E402
from circulation.services import CirculationService  # noqa: E402

DEMO_USERS = {
    "demo_admin": {
        "first_name": "Демо",
        "last_name": "Администратор",
        "faculty": "Клуб",
        "group": "DEMO",
        "password": "demo-admin-password-2026",
        "role": UserRole.Role.ADMIN.value,
    },
    "demo_librarian": {
        "first_name": "Демо",
        "last_name": "Библиотекарь",
        "faculty": "Клуб",
        "group": "DEMO",
        "password": "demo-librarian-password-2026",
        "role": UserRole.Role.LIBRARIAN.value,
    },
    "demo_reader": {
        "first_name": "Демо",
        "last_name": "Читатель",
        "faculty": "Прикладная информатика",
        "group": "ДЕМО-1",
        "password": "demo-reader-password-2026",
        "role": UserRole.Role.READER.value,
    },
    "demo_reader2": {
        "first_name": "Второй",
        "last_name": "Читатель",
        "faculty": "Программирование",
        "group": "ДЕМО-2",
        "password": "demo-reader2-password-2026",
        "role": UserRole.Role.READER.value,
    },
}

DEMO_CATALOG = [
    {
        "title": "Алгоритмы и структуры данных",
        "author": "А. Иванов",
        "category": "Программирование",
        "isbn": "DEMO-ISBN-001",
        "copies": [("DEMO-001-1", BookCopy.Status.OK), ("DEMO-001-2", BookCopy.Status.OK)],
    },
    {
        "title": "Основы PostgreSQL",
        "author": "Б. Петрова",
        "category": "Базы данных",
        "isbn": "DEMO-ISBN-002",
        "copies": [("DEMO-002-1", BookCopy.Status.OK), ("DEMO-002-2", BookCopy.Status.DAMAGED)],
    },
    {
        "title": "История студенческой библиотеки",
        "author": "В. Сидоров",
        "category": "Художественная литература",
        "isbn": "DEMO-ISBN-003",
        "copies": [("DEMO-003-1", BookCopy.Status.OK)],
    },
    {
        "title": "Практикум по SQL",
        "author": "А. Иванов",
        "category": "Базы данных",
        "isbn": "DEMO-ISBN-004",
        "copies": [("DEMO-004-1", BookCopy.Status.OK), ("DEMO-004-2", BookCopy.Status.OK)],
    },
    {
        "title": "Веб-разработка на Django",
        "author": "Б. Петрова",
        "category": "Программирование",
        "isbn": "DEMO-ISBN-005",
        "copies": [("DEMO-005-1", BookCopy.Status.OK), ("DEMO-005-2", BookCopy.Status.OK)],
    },
]


def _check_demo_database() -> None:
    db_name = str(connection.settings_dict["NAME"])
    lowered = db_name.lower()
    if settings.SETTINGS_MODULE.endswith("production") or any(
        marker in lowered for marker in ("test", "qa")
    ):
        raise SystemExit(
            f"refusing to seed demo data into database {db_name!r} "
            f"with settings {settings.SETTINGS_MODULE!r}"
        )


def _ensure_user(username: str, fields: dict[str, str]) -> User:
    user = User.objects.filter(username=username).first()
    if user is None:
        user = register_user(
            username=username,
            first_name=fields["first_name"],
            last_name=fields["last_name"],
            faculty=fields["faculty"],
            group=fields["group"],
            password=fields["password"],
            correlation_id=uuid4(),
        )
    elif not user.check_password(fields["password"]):
        user.set_password(fields["password"])
        user.save(update_fields=["password"])
    return user


def _ensure_demo_users() -> dict[str, User]:
    admin = _ensure_user("demo_admin", DEMO_USERS["demo_admin"])
    # Bootstrap the first admin role, then synchronize staff/permissions via
    # the same public service used by normal role changes.
    UserRole.objects.update_or_create(
        user=admin,
        defaults={"role": UserRole.Role.ADMIN.value},
    )
    access = DjangoUserAccessService()
    access.assign_role(
        admin,
        int(admin.pk),
        UserRole.Role.ADMIN.value,
        correlation_id=uuid4(),
    )

    users: dict[str, User] = {"demo_admin": admin}
    for username, fields in DEMO_USERS.items():
        if username == "demo_admin":
            continue
        user = _ensure_user(username, fields)
        access.assign_role(
            admin,
            int(user.pk),
            fields["role"],
            correlation_id=uuid4(),
        )
        users[username] = user
    return users


def _ensure_demo_catalog() -> list[Book]:
    books: list[Book] = []
    for item in DEMO_CATALOG:
        category, _ = Category.objects.get_or_create(name=item["category"])
        author, _ = Author.objects.get_or_create(name=item["author"])
        book, _ = Book.objects.get_or_create(
            title=item["title"],
            defaults={"category": category, "isbn": item["isbn"]},
        )
        if int(book.category_id) != int(category.pk) or book.isbn != item["isbn"]:
            book.category = category
            book.isbn = item["isbn"]
            book.save(update_fields=["category", "isbn"])
        book.authors.set([author])
        for inventory_number, status in item["copies"]:
            BookCopy.objects.get_or_create(
                inventory_number=inventory_number,
                defaults={"book": book, "status": status},
            )
        books.append(book)
    return books


def main() -> None:
    _check_demo_database()
    users = _ensure_demo_users()
    books = _ensure_demo_catalog()

    # One active loan makes the reader account and librarian return flow
    # immediately visible; repeated runs do not create duplicates.
    first_copy = BookCopy.objects.get(inventory_number="DEMO-001-1")
    if not Loan.objects.filter(copy=first_copy, reader=users["demo_reader"]).exists():
        CirculationService().issue_loan(
            users["demo_librarian"],
            reader_id=int(users["demo_reader"].pk),
            copy_id=int(first_copy.pk),
            due_date=default_due_date(),
            correlation_id=uuid4(),
        )

    summary = {
        "event": "demo_seed",
        "database": connection.settings_dict["NAME"],
        "users": sorted(users),
        "books": len(books),
        "copies": BookCopy.objects.filter(book__in=books).count(),
        "active_loans": Loan.objects.filter(
            copy__book__in=books, status=Loan.Status.ACTIVE
        ).count(),
        "credentials_doc": "docs/DEMO-SCENARIO.md",
    }
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
