from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import connection, connections, transaction
from django.utils import timezone

from accounts.contracts import UserAccessService
from accounts.models import User
from audit.models import AuditEvent
from catalog.models import Book
from circulation.constants import CLUB_TZ
from circulation.contracts import CirculationConflictError, ReturnResult
from circulation.models import Loan, ReturnIdempotencyRecord
from circulation.queries import active_loans, default_due_date
from circulation.services import CirculationService
from tests.factories import make_book_copy, make_loan, make_user

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]
ops = CirculationService()


def race(left: Callable[[], object], right: Callable[[], object]) -> list[object]:
    barrier = Barrier(2, timeout=15)

    def run(operation: Callable[[], object]) -> object:
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '5s'")
                cursor.execute("SET statement_timeout = '10s'")
            barrier.wait()
            return operation()
        except CirculationConflictError as exc:
            return type(exc).__name__
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(run, op) for op in (left, right)]
        return [result.result(timeout=30) for result in results]


def test_two_issues() -> None:
    actor = make_user(role="librarian")
    copy = make_book_copy()
    first, second = make_user(), make_user()

    def issue(reader: User) -> Loan:
        return ops.issue_loan(
            actor,
            reader_id=reader.pk,
            copy_id=copy.pk,
            due_date=default_due_date(),
            correlation_id=uuid4(),
        )

    results = race(lambda: issue(first), lambda: issue(second))
    assert results.count("CirculationConflictError") == 1
    winner = Loan.objects.get()
    assert winner in results and winner.status == "ACTIVE"
    assert AuditEvent.objects.get(action="loan.issued").entity_id == winner.pk


@pytest.mark.parametrize("same", [True, False])
def test_concurrent_key(same: bool) -> None:
    actor = make_user(role="admin")
    first = make_loan()
    second = first if same else make_loan()
    key = uuid4()

    def close(loan: Loan) -> ReturnResult:
        return ops.return_loan(
            actor, loan_id=loan.pk, copy_status="OK", idempotency_key=key, correlation_id=uuid4()
        )

    results = race(lambda: close(first), lambda: close(second))
    record = ReturnIdempotencyRecord.objects.get()
    assert record.key == key and record.actor_id == actor.pk
    assert AuditEvent.objects.get().entity_id == record.loan_id
    assert Loan.objects.get(status="RETURNED").closed_at == record.closed_at
    assert Loan.objects.filter(status="ACTIVE").count() == int(not same)
    assert ReturnResult(record.loan_id, record.closed_at, "OK") in results
    if same:
        assert ReturnResult(record.loan_id, record.closed_at, "OK", True) in results
    else:
        assert "ReturnIdempotencyConflictError" in results


def test_last_overdue_return_against_issue() -> None:
    actor, reader = make_user(role="admin"), make_user()
    now = timezone.now()
    old = make_loan(
        reader=reader,
        issued_at=now - timedelta(days=3),
        due_date=now.astimezone(CLUB_TZ).date() - timedelta(days=1),
    )
    copy = make_book_copy()
    returned, issued = race(
        lambda: ops.return_loan(
            actor, loan_id=old.pk, copy_status="OK", idempotency_key=uuid4(), correlation_id=uuid4()
        ),
        lambda: ops.issue_loan(
            actor,
            reader_id=reader.pk,
            copy_id=copy.pk,
            due_date=default_due_date(),
            correlation_id=uuid4(),
        ),
    )
    assert isinstance(returned, ReturnResult)
    assert issued == "OverdueLoanBlockError" or isinstance(issued, Loan)
    old.refresh_from_db()
    assert old.status == "RETURNED"
    assert AuditEvent.objects.filter(action="loan.returned").count() == 1
    assert (
        Loan.objects.filter(status="ACTIVE").count()
        == AuditEvent.objects.filter(action="loan.issued").count()
        == int(isinstance(issued, Loan))
    )


@pytest.mark.parametrize("archive", [True, False])
def test_issue_waits_for_committed_parent_update(archive: bool) -> None:
    """Exercise PostgreSQL row visibility only, independently of the service races."""
    actor, reader = make_user(role="admin"), make_user()
    copy = make_book_copy()
    ready = Barrier(2, timeout=12)

    def update_parent() -> None:
        with transaction.atomic():
            if archive:
                Book.objects.filter(pk=copy.book_id).update(archived_at=timezone.now())
            else:
                User.objects.filter(pk=reader.pk).update(is_active=False)
            ready.wait()

    def issue() -> Loan:
        ready.wait()
        return ops.issue_loan(
            actor,
            reader_id=reader.pk,
            copy_id=copy.pk,
            due_date=default_due_date(),
            correlation_id=uuid4(),
        )

    assert race(update_parent, issue) == [
        None,
        "CirculationConflictError" if archive else "InactiveReaderError",
    ]
    assert not Loan.objects.exists() and not AuditEvent.objects.exists()


def test_issue_against_guarded_archive() -> None:
    actor, reader = make_user(role="librarian"), make_user()
    copy = make_book_copy()
    archived, issued = race(
        lambda: ops.archive_book(actor, copy.book_id, correlation_id=uuid4()),
        lambda: ops.issue_loan(
            actor,
            reader_id=reader.pk,
            copy_id=copy.pk,
            due_date=default_due_date(),
            correlation_id=uuid4(),
        ),
    )
    copy.book.refresh_from_db()
    event = AuditEvent.objects.get()
    if archived is None:
        assert issued == "CirculationConflictError"
        assert copy.book.archived_at is not None and not Loan.objects.exists()
        assert event.action == "book.archived" and event.entity_id == copy.book_id
    else:
        assert archived == "CirculationConflictError" and copy.book.archived_at is None
        assert Loan.objects.get(status="ACTIVE") == issued
        assert event.action == "loan.issued" and event.entity_id == Loan.objects.get().pk


def test_issue_against_accounts_deactivation() -> None:
    services = pytest.importorskip("accounts.services", reason="requires FEAT-01")
    access: UserAccessService = services.DjangoUserAccessService()
    admin, reader = make_user(role="admin"), make_user()
    existing = make_loan(reader=reader)
    copy = make_book_copy()
    # FEAT-04 checks this predicate before asking for confirmation.
    assert active_loans(admin).filter(reader_id=reader.pk).exists()
    deactivated, issued = race(
        lambda: access.deactivate_user(admin, reader.pk, correlation_id=uuid4()),
        lambda: ops.issue_loan(
            admin,
            reader_id=reader.pk,
            copy_id=copy.pk,
            due_date=default_due_date(),
            correlation_id=uuid4(),
        ),
    )
    reader.refresh_from_db()
    assert deactivated == reader and not reader.is_active and reader.auth_version == 1
    assert issued == "InactiveReaderError" or isinstance(issued, Loan)
    previous_due = existing.due_date
    existing.refresh_from_db()
    assert existing.status == "ACTIVE" and existing.due_date == previous_due
    assert AuditEvent.objects.get(action="user.deactivated").entity_id == reader.pk
    assert AuditEvent.objects.count() == 1 + int(isinstance(issued, Loan))
    assert Loan.objects.filter(reader=reader, status="ACTIVE").count() == AuditEvent.objects.count()
    if isinstance(issued, Loan):
        assert Loan.objects.get(copy=copy) == issued
        assert AuditEvent.objects.get(action="loan.issued").entity_id == issued.pk
