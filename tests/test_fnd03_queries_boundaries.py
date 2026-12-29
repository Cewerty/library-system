from __future__ import annotations

import ast
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.utils import timezone

from catalog.models import BookCopy
from circulation.models import Loan
from circulation.queries import available_count, available_counts, own_loans
from tests.factories import make_book, make_book_copy, make_loan, make_user

PROJECT_ROOT = Path(__file__).resolve().parent.parent

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def test_available_counts_excludes_archived_bad_status_and_active_loans() -> None:
    reader = make_user()
    book = make_book()
    free_copy = make_book_copy(book=book, inventory_number="S-FREE")
    active_copy = make_book_copy(book=book, inventory_number="S-ACTIVE")
    archived_copy = make_book_copy(book=book, archived_at=timezone.now())
    damaged = make_book_copy(book=book, status=BookCopy.Status.DAMAGED)
    lost = make_book_copy(book=book, status=BookCopy.Status.LOST)
    written_off = make_book_copy(book=book, status=BookCopy.Status.WRITTEN_OFF)
    active_loan = make_loan(copy=active_copy, reader=reader)

    archived_book = make_book()
    make_book_copy(book=archived_book, inventory_number="S-ARCH-BOOK")
    archived_book.archived_at = timezone.now()
    archived_book.save(update_fields=["archived_at"])

    counts = available_counts([book.pk, archived_book.pk, 999999])
    assert counts[book.pk] == 1
    assert counts[archived_book.pk] == 0
    assert counts[999999] == 0
    assert available_count(book.pk) == 1
    assert available_counts([book.pk, book.pk]) == {book.pk: 1}
    assert dict(available_counts([])) == {}

    # Returned loan frees the copy without editing any stored counter.
    active_loan.status = Loan.Status.RETURNED
    active_loan.closed_at = timezone.now()
    active_loan.save(update_fields=["status", "closed_at"])
    assert available_count(book.pk) == 2
    assert active_copy.archived_at is None
    assert archived_copy.pk not in {free_copy.pk, active_copy.pk}
    assert damaged.pk and lost.pk and written_off.pk


def test_own_loans_scopes_by_reader_and_computes_local_overdue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2026-12-16 20:00 UTC is 2026-12-17 01:00 in Asia/Yekaterinburg.
    fixed_now = datetime(2026, 12, 16, 20, 0, tzinfo=UTC)
    monkeypatch.setattr(
        "circulation.queries.timezone",
        SimpleNamespace(now=lambda: fixed_now),
    )
    reader = make_user()
    other_reader = make_user()
    book1 = make_book(title="Книга 1")
    book2 = make_book(title="Книга 2")
    book3 = make_book(title="Книга 3")

    overdue_active = make_loan(
        copy=make_book_copy(book=book1),
        reader=reader,
        issued_at=datetime(2026, 12, 10, 10, 0, tzinfo=UTC),
        due_date=date(2026, 12, 16),
        status=Loan.Status.ACTIVE,
    )
    due_today_active = make_loan(
        copy=make_book_copy(book=book2),
        reader=reader,
        issued_at=datetime(2026, 12, 10, 10, 0, tzinfo=UTC),
        due_date=date(2026, 12, 17),
        status=Loan.Status.ACTIVE,
    )
    returned_overdue_date = make_loan(
        copy=make_book_copy(book=book3),
        reader=reader,
        issued_at=datetime(2026, 12, 10, 10, 0, tzinfo=UTC),
        due_date=date(2026, 12, 16),
        status=Loan.Status.RETURNED,
        closed_at=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
    )
    other_reader_loan = make_loan(
        copy=make_book_copy(book=book1),
        reader=other_reader,
        issued_at=datetime(2026, 12, 10, 10, 0, tzinfo=UTC),
        due_date=date(2026, 12, 16),
    )

    views = own_loans(reader.pk)
    assert {view.loan_id for view in views} == {
        overdue_active.pk,
        due_today_active.pk,
        returned_overdue_date.pk,
    }
    assert other_reader_loan.pk not in {view.loan_id for view in views}

    by_id = {view.loan_id: view for view in views}
    assert by_id[overdue_active.pk].is_overdue is True
    assert by_id[overdue_active.pk].book_title == "Книга 1"
    assert by_id[due_today_active.pk].is_overdue is False
    assert by_id[returned_overdue_date.pk].is_overdue is False
    assert by_id[returned_overdue_date.pk].status == "RETURNED"
    assert by_id[overdue_active.pk].closed_at is None
    assert by_id[returned_overdue_date.pk].closed_at is not None


def _imports_in_app(app_name: str) -> dict[Path, set[str]]:
    app_dir = PROJECT_ROOT / app_name
    result: dict[Path, set[str]] = {}
    for path in app_dir.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module)
                if node.module == "":
                    continue
                for alias in node.names:
                    imports.add(f"{node.module}.{alias.name}")
        result[path] = imports
    return result


def test_import_boundaries_between_django_apps() -> None:
    accounts_imports = _imports_in_app("accounts")
    catalog_imports = _imports_in_app("catalog")
    circulation_imports = _imports_in_app("circulation")
    audit_imports = _imports_in_app("audit")

    for path, imports in accounts_imports.items():
        assert not any(name.startswith(("catalog", "circulation")) for name in imports), (
            f"accounts boundary violation in {path}: {imports}"
        )

    for path, imports in catalog_imports.items():
        assert not any(name.startswith("circulation") for name in imports), (
            f"catalog must not import circulation in {path}: {imports}"
        )

    for path, imports in circulation_imports.items():
        assert not any(name.startswith("accounts.tokens") for name in imports), (
            f"domain module must not import Token Service in {path}: {imports}"
        )

    for path, imports in audit_imports.items():
        assert not any(
            name.startswith(
                (
                    "accounts.services",
                    "accounts.identity",
                    "accounts.tokens",
                    "catalog",
                    "circulation",
                )
            )
            for name in imports
        ), f"audit must not import domain application services in {path}: {imports}"

    # All four apps are installed and web, if present, has no models/migrations.
    assert {"accounts", "catalog", "circulation", "audit"}.issubset(set(settings.INSTALLED_APPS))
    web_dir = PROJECT_ROOT / "web"
    if web_dir.exists():
        assert not (web_dir / "models.py").exists()
        assert not (web_dir / "migrations").exists()
