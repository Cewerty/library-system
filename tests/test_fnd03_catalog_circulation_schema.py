from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models.deletion import ProtectedError

from catalog.models import Author, Book, BookCopy
from circulation.models import Loan, ReturnIdempotencyRecord
from tests.factories import (
    make_book_copy,
    make_category,
    make_loan,
    make_return_record,
    make_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def assert_db_rejects(sql: str, params: tuple[Any, ...]) -> None:
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(sql, params)


def insert_loan_raw(
    *,
    copy_id: int,
    reader_id: int,
    issued_at: datetime,
    due_date: date,
    status: str = "ACTIVE",
    closed_at: datetime | None = None,
    cancellation_reason: str | None = None,
) -> int:
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO circulation_loan
                (copy_id, reader_id, issued_at, due_date, status, closed_at,
                 cancellation_reason)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            [
                copy_id,
                reader_id,
                issued_at,
                due_date,
                status,
                closed_at,
                cancellation_reason,
            ],
        )
        row = cursor.fetchone()
        assert row is not None
        return int(row[0])


def assert_loan_insert_rejected(**kwargs: object) -> None:
    with pytest.raises(IntegrityError):
        insert_loan_raw(**kwargs)  # type: ignore[arg-type]


def test_catalog_constraints_and_trim() -> None:
    category = make_category(name="  Категория  ")
    assert category.name == "Категория"

    book = Book.objects.create(
        title="  Книга  ",
        category=category,
        isbn="same-isbn",
    )
    assert book.title == "Книга"
    second_book = Book.objects.create(title="Вторая", category=category, isbn="same-isbn")
    assert second_book.isbn == "same-isbn"

    author = Author.objects.create(name="  Автор  ")
    assert author.name == "Автор"
    book.authors.add(author)
    book.authors.add(Author.objects.create(name="Второй автор"))
    assert book.authors.count() == 2

    empty_authors_book = Book.objects.create(title="Без авторов", category=category)
    assert empty_authors_book.authors.count() == 0

    with pytest.raises(ValidationError):
        bad_book = Book(title="   ", category=category)
        bad_book.full_clean()

    copy = BookCopy.objects.create(
        book=book,
        inventory_number="  ABC-001  ",
        status=BookCopy.Status.OK,
    )
    assert copy.inventory_number == "ABC-001"

    with pytest.raises(IntegrityError), transaction.atomic():
        BookCopy.objects.create(
            book=book,
            inventory_number=" ABC-001 ",
            status=BookCopy.Status.OK,
        )

    assert_db_rejects(
        "UPDATE catalog_book SET title = '' WHERE id = %s",
        (book.pk,),
    )
    assert_db_rejects(
        "UPDATE catalog_book SET title = '   ' WHERE id = %s",
        (book.pk,),
    )
    assert_db_rejects(
        "UPDATE catalog_book SET title = ' Книга ' WHERE id = %s",
        (book.pk,),
    )
    assert_db_rejects(
        "UPDATE catalog_book SET category_id = NULL WHERE id = %s",
        (book.pk,),
    )
    assert_db_rejects(
        "UPDATE catalog_bookcopy SET inventory_number = '' WHERE id = %s",
        (copy.pk,),
    )
    assert_db_rejects(
        "UPDATE catalog_bookcopy SET inventory_number = '   ' WHERE id = %s",
        (copy.pk,),
    )
    assert_db_rejects(
        "UPDATE catalog_bookcopy SET inventory_number = ' ABC-001 ' WHERE id = %s",
        (copy.pk,),
    )
    assert_db_rejects(
        "UPDATE catalog_bookcopy SET status = 'ON_LOAN' WHERE id = %s",
        (copy.pk,),
    )
    assert_db_rejects("UPDATE catalog_bookcopy SET book_id = NULL WHERE id = %s", (copy.pk,))

    with pytest.raises(ProtectedError):
        category.delete()
    with pytest.raises(ProtectedError):
        book.delete()


def test_ac_circ_14_status_and_closed_at_constraints() -> None:
    copy = make_book_copy()
    reader = make_user()
    issued = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)

    active_id = insert_loan_raw(
        copy_id=copy.pk,
        reader_id=reader.pk,
        issued_at=issued,
        due_date=date(2026, 12, 29),
        status="ACTIVE",
        closed_at=None,
    )
    assert active_id > 0

    # ACTIVE with closed_at is rejected.
    assert_loan_insert_rejected(
        copy_id=make_book_copy().pk,
        reader_id=reader.pk,
        issued_at=issued,
        due_date=date(2026, 12, 29),
        status="ACTIVE",
        closed_at=issued,
    )

    # ACTIVE can be compensated back to closed_at=NULL via UPDATE.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO circulation_loan "
            "(copy_id, reader_id, issued_at, due_date, status, closed_at, cancellation_reason) "
            "VALUES (%s, %s, %s, %s, 'RETURNED', %s, NULL) RETURNING id",
            [
                make_book_copy().pk,
                reader.pk,
                issued,
                date(2026, 12, 29),
                issued + timedelta(hours=1),
            ],
        )
        returned_id = int(cursor.fetchone()[0])  # type: ignore[index]
        cursor.execute(
            "UPDATE circulation_loan SET status = 'ACTIVE', closed_at = NULL WHERE id = %s",
            [returned_id],
        )

    for status in ("RETURNED", "LOST", "CANCELLED"):
        reason = "ошибка выдачи" if status == "CANCELLED" else None
        assert_loan_insert_rejected(
            copy_id=make_book_copy().pk,
            reader_id=reader.pk,
            issued_at=issued,
            due_date=date(2026, 12, 29),
            status=status,
            closed_at=None,
            cancellation_reason=reason,
        )

    # closed_at == issued_at and later value are allowed.
    for offset in (timedelta(0), timedelta(seconds=1)):
        status = "RETURNED"
        loan_id = insert_loan_raw(
            copy_id=make_book_copy().pk,
            reader_id=reader.pk,
            issued_at=issued,
            due_date=date(2026, 12, 29),
            status=status,
            closed_at=issued + offset,
        )
        assert loan_id > 0

    # closed_at earlier than issued_at is rejected.
    assert_loan_insert_rejected(
        copy_id=make_book_copy().pk,
        reader_id=reader.pk,
        issued_at=issued,
        due_date=date(2026, 12, 29),
        status="RETURNED",
        closed_at=issued - timedelta(seconds=1),
    )
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE circulation_loan SET closed_at = %s WHERE id = %s",
            [issued - timedelta(seconds=1), active_id],
        )

    # Invalid status values and cancellation reasons.
    assert_loan_insert_rejected(
        copy_id=make_book_copy().pk,
        reader_id=reader.pk,
        issued_at=issued,
        due_date=date(2026, 12, 29),
        status="OVERDUE",
        closed_at=issued,
    )
    for reason in ("   ", "", " причина "):
        assert_loan_insert_rejected(
            copy_id=make_book_copy().pk,
            reader_id=reader.pk,
            issued_at=issued,
            due_date=date(2026, 12, 29),
            status="CANCELLED",
            closed_at=issued,
            cancellation_reason=reason,
        )
    assert_loan_insert_rejected(
        copy_id=make_book_copy().pk,
        reader_id=reader.pk,
        issued_at=issued,
        due_date=date(2026, 12, 29),
        status="RETURNED",
        closed_at=issued,
        cancellation_reason="лишняя причина",
    )

    cancelled_id = insert_loan_raw(
        copy_id=make_book_copy().pk,
        reader_id=reader.pk,
        issued_at=issued,
        due_date=date(2026, 12, 29),
        status="CANCELLED",
        closed_at=issued,
        cancellation_reason="ошибочная выдача",
    )
    assert cancelled_id > 0


def test_ac_circ_08_due_date_calendar_constraint_is_timezone_independent() -> None:
    reader = make_user()
    copy_ids = [make_book_copy().pk for _ in range(30)]
    issued_before_midnight = datetime(2026, 12, 15, 18, 59, 59, tzinfo=UTC)  # 23:59:59 Dec 15
    issued_at_midnight = datetime(2026, 12, 15, 19, 0, 0, tzinfo=UTC)  # 00:00:00 Dec 16
    local_dec15 = date(2026, 12, 15)
    local_dec16 = date(2026, 12, 16)

    with connection.cursor() as cursor:
        cursor.execute("SHOW TimeZone")
        original_timezone = str(cursor.fetchone()[0])  # type: ignore[index]

    try:
        for timezone_name in ("UTC", "Asia/Yekaterinburg", "America/Los_Angeles"):
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('TimeZone', %s, false)", [timezone_name])

            # 2026-12-15 18:59:59Z is still Dec 15 in Asia/Yekaterinburg.
            allowed_before = insert_loan_raw(
                copy_id=copy_ids.pop(),
                reader_id=reader.pk,
                issued_at=issued_before_midnight,
                due_date=local_dec15,
                status="RETURNED",
                closed_at=issued_before_midnight,
            )
            assert allowed_before > 0

            assert_loan_insert_rejected(
                copy_id=copy_ids.pop(),
                reader_id=reader.pk,
                issued_at=issued_before_midnight,
                due_date=local_dec15 - timedelta(days=1),
                status="RETURNED",
                closed_at=issued_before_midnight,
            )

            # 2026-12-15 19:00:00Z is already Dec 16 in Asia/Yekaterinburg.
            allowed_midnight = insert_loan_raw(
                copy_id=copy_ids.pop(),
                reader_id=reader.pk,
                issued_at=issued_at_midnight,
                due_date=local_dec16,
                status="RETURNED",
                closed_at=issued_at_midnight,
            )
            assert allowed_midnight > 0

            assert_loan_insert_rejected(
                copy_id=copy_ids.pop(),
                reader_id=reader.pk,
                issued_at=issued_at_midnight,
                due_date=local_dec15,
                status="RETURNED",
                closed_at=issued_at_midnight,
            )

            for days in (0, 1, 14):
                loan_id = insert_loan_raw(
                    copy_id=copy_ids.pop(),
                    reader_id=reader.pk,
                    issued_at=issued_at_midnight,
                    due_date=local_dec16 + timedelta(days=days),
                    status="RETURNED",
                    closed_at=issued_at_midnight,
                )
                assert loan_id > 0

            assert_loan_insert_rejected(
                copy_id=copy_ids.pop(),
                reader_id=reader.pk,
                issued_at=issued_at_midnight,
                due_date=local_dec16 - timedelta(days=1),
                status="RETURNED",
                closed_at=issued_at_midnight,
            )

            # UPDATE is checked as well.
            update_loan = make_loan(
                copy=make_book_copy(),
                reader=reader,
                issued_at=issued_at_midnight,
                due_date=local_dec16,
                status=Loan.Status.RETURNED,
                closed_at=issued_at_midnight,
            )
            with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE circulation_loan SET due_date = %s WHERE id = %s",
                    [local_dec15, update_loan.pk],
                )
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('TimeZone', %s, false)", [original_timezone])


def test_inv_01_partial_unique_active_loan_per_copy() -> None:
    copy = make_book_copy()
    reader = make_user()
    issued = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)

    active_id = insert_loan_raw(
        copy_id=copy.pk,
        reader_id=reader.pk,
        issued_at=issued,
        due_date=date(2026, 12, 29),
        status="ACTIVE",
        closed_at=None,
    )
    assert active_id > 0

    assert_loan_insert_rejected(
        copy_id=copy.pk,
        reader_id=reader.pk,
        issued_at=issued + timedelta(seconds=1),
        due_date=date(2026, 12, 29),
        status="ACTIVE",
        closed_at=None,
    )

    # Completed loans of the same copy do not block each other.
    for status, reason in (
        ("RETURNED", None),
        ("LOST", None),
        ("CANCELLED", "ошибочная выдача"),
    ):
        loan_id = insert_loan_raw(
            copy_id=copy.pk,
            reader_id=reader.pk,
            issued_at=issued - timedelta(days=2),
            due_date=date(2026, 12, 20),
            status=status,
            closed_at=issued - timedelta(days=1),
            cancellation_reason=reason,
        )
        assert loan_id > 0

    # Another copy for the same reader may be active at the same time.
    second_copy = make_book_copy()
    second_active = insert_loan_raw(
        copy_id=second_copy.pk,
        reader_id=reader.pk,
        issued_at=issued,
        due_date=date(2026, 12, 29),
        status="ACTIVE",
        closed_at=None,
    )
    assert second_active > 0

    # Once a completed copy is free, a new ACTIVE loan is allowed.
    free_copy = make_book_copy()
    insert_loan_raw(
        copy_id=free_copy.pk,
        reader_id=reader.pk,
        issued_at=issued - timedelta(days=2),
        due_date=date(2026, 12, 20),
        status="RETURNED",
        closed_at=issued - timedelta(days=1),
    )
    new_active = insert_loan_raw(
        copy_id=free_copy.pk,
        reader_id=reader.pk,
        issued_at=issued,
        due_date=date(2026, 12, 29),
        status="ACTIVE",
        closed_at=None,
    )
    assert new_active > 0


def test_return_idempotency_record_unique_actor_key_and_status() -> None:
    actor = make_user(role="librarian")
    other_actor = make_user(role="librarian")
    loan = make_loan(status=Loan.Status.RETURNED, closed_at=datetime.now(UTC))
    key = make_return_record(actor=actor, loan=loan).key

    with pytest.raises(IntegrityError), transaction.atomic():
        make_return_record(actor=actor, loan=loan, key=key)

    # Same UUID is allowed for a different actor.
    record = make_return_record(actor=other_actor, loan=loan, key=key)
    assert record.key == key

    with pytest.raises(IntegrityError), transaction.atomic():
        ReturnIdempotencyRecord.objects.create(
            actor=actor,
            loan=loan,
            key=make_return_record(actor=actor, loan=loan).key,
            copy_status="LOST",
            closed_at=datetime.now(UTC),
        )
