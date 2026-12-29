from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import User, UserRole
from audit.contracts import format_audit_datetime
from audit.models import AuditEvent
from audit.queries import audit_event, audit_events
from audit.recorder import DjangoAuditRecorder
from catalog.models import Book
from circulation.contracts import (
    CirculationConflictError,
    CirculationValidationError,
    GuardedCirculationOperations,
    InactiveReaderError,
    OverdueLoanBlockError,
    ReturnIdempotencyConflictError,
)
from circulation.models import Loan, ReturnIdempotencyRecord
from circulation.queries import (
    active_loans,
    available_count,
    available_counts,
    default_due_date,
    overdue_loans,
    own_loans,
    reader_by_username,
)
from circulation.services import CirculationService
from tests.factories import (
    make_author,
    make_book,
    make_book_copy,
    make_category,
    make_loan,
    make_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.django_db]
ops: GuardedCirculationOperations = CirculationService()


def test_scope_and_reader_lookup() -> None:
    staff = make_user(role="librarian")
    admin = make_user(role="admin")
    reader = make_user()
    assert reader_by_username(staff, reader.username.upper()).reader_id == reader.pk
    now = timezone.now()
    recorder = DjangoAuditRecorder()

    def event(action: str, entity: str) -> AuditEvent:
        return recorder.record(
            actor=admin,
            action=action,
            entity_type=entity,
            entity_id=1,
            correlation_id=uuid4(),
            occurred_at=now,
            payload={} if action == "user.registered" else {"changed_fields": ["name"]},
        )

    first = event("author.created", "author")
    hidden = event("user.registered", "user")
    forged = event("user.registered", "author")
    second = event("author.updated", "author")
    assert list(audit_events(admin)) == [second, forged, hidden, first]
    assert list(audit_events(staff)[:1]) == [second]
    assert list(audit_events(staff)[1:2]) == [first]
    assert not audit_events(staff, entity_type="user").exists()
    assert not audit_events(staff, action="user.registered", entity_id=1).exists()
    assert audit_event(staff, first.pk) == first
    for secret in (hidden, forged):
        with pytest.raises(AuditEvent.DoesNotExist):
            audit_event(staff, secret.pk)
    UserRole.objects.filter(user=staff).update(role="reader")
    for actor in (reader, staff, User()):
        with pytest.raises(PermissionDenied):
            audit_events(actor)
        with pytest.raises(PermissionDenied):
            reader_by_username(actor, reader.username)
        with pytest.raises(PermissionDenied):
            active_loans(actor)


def test_midnight_availability_overdue_and_cancellation(monkeypatch: pytest.MonkeyPatch) -> None:
    actor, reader = make_user(role="admin"), make_user()
    first = make_book_copy()
    second = make_book_copy(book=first.book)
    now = datetime(2026, 1, 1, 18, 59, 59, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: now)
    assert default_due_date() == date(2026, 1, 15)

    def issue(copy_id: int, days: int = 0) -> Loan:
        return ops.issue_loan(
            actor,
            reader_id=reader.pk,
            copy_id=copy_id,
            due_date=date(2026, 1, 1) + timedelta(days=days),
            correlation_id=uuid4(),
        )

    assert available_counts([first.book_id]) == {first.book_id: 2}
    with pytest.raises(CirculationValidationError):
        issue(first.pk, -1)
    loan = issue(first.pk)
    assert available_count(first.book_id) == 1
    other = issue(second.pk, 1)
    assert not overdue_loans(actor).exists()
    now += timedelta(seconds=1)
    assert list(overdue_loans(actor)) == [loan]
    assert list(active_loans(actor)) == [loan, other]
    assert len(own_loans(reader.pk)) == 2
    assert not own_loans(actor.pk)
    third = make_book_copy()
    with pytest.raises(OverdueLoanBlockError):
        issue(third.pk, 14)
    with pytest.raises(CirculationValidationError):
        ops.cancel_loan(actor, loan_id=loan.pk, reason="  ", correlation_id=uuid4())
    cancelled = ops.cancel_loan(actor, loan_id=loan.pk, reason=" mistake ", correlation_id=uuid4())
    assert cancelled.cancellation_reason == "mistake"
    assert not overdue_loans(actor).exists()
    assert available_count(first.book_id) == 1
    with pytest.raises(CirculationConflictError):
        ops.cancel_loan(actor, loan_id=loan.pk, reason="again", correlation_id=uuid4())
    issue(third.pk, 14)
    assert AuditEvent.objects.filter(action="loan.issued").count() == 3
    assert AuditEvent.objects.filter(action="loan.cancelled").count() == 1


@pytest.mark.parametrize("status", ["OK", "DAMAGED"])
def test_replay_and_compensation(status: str) -> None:
    actor = make_user(role="librarian")
    loan = make_loan()
    key = uuid4()

    def give_back():
        return ops.return_loan(
            actor, loan_id=loan.pk, copy_status=status, idempotency_key=key, correlation_id=uuid4()
        )

    with CaptureQueriesContext(connection) as captured:
        result = give_back()
    statements = [query["sql"] for query in captured.captured_queries]
    locks = [
        sql.split(" FROM ")[1].split()[0].strip('"') for sql in statements if "FOR UPDATE" in sql
    ]
    assert locks == ["accounts_user", "catalog_book", "catalog_bookcopy", "circulation_loan"]
    # The operation and idempotency helper each have one savepoint under pytest's transaction.
    assert sum(sql.startswith("SAVEPOINT ") for sql in statements) == 2
    loan.copy.refresh_from_db()
    assert loan.copy.status == status
    assert result.copy_status == status
    original = AuditEvent.objects.get()
    assert original.action == "loan.returned"
    assert original.payload["copy_status_after"] == status
    assert available_count(loan.copy.book_id) == int(status == "OK")
    with pytest.raises(CirculationConflictError):
        ops.return_loan(
            actor,
            loan_id=loan.pk,
            copy_status=status,
            idempotency_key=uuid4(),
            correlation_id=uuid4(),
        )
    with pytest.raises(ReturnIdempotencyConflictError):
        ops.return_loan(
            actor,
            loan_id=loan.pk,
            copy_status="OK" if status == "DAMAGED" else "DAMAGED",
            idempotency_key=key,
            correlation_id=uuid4(),
        )
    with pytest.raises(CirculationValidationError):
        ops.reverse_return(actor, loan_id=loan.pk, reason=" ", correlation_id=uuid4())
    make_loan(reader=loan.reader)
    ops.reverse_return(actor, loan_id=loan.pk, reason="wrong copy", correlation_id=uuid4())
    loan.copy.refresh_from_db()
    assert loan.copy.status == "OK"
    reversal = AuditEvent.objects.get(action="loan.return_reversal")
    assert reversal.payload["closed_at_before"] == format_audit_datetime(result.closed_at)
    replay = give_back()
    assert replay.copy_status == status
    loan.copy.refresh_from_db()
    assert loan.copy.status == "OK"
    assert replay.replayed and replay.closed_at == result.closed_at
    loan.refresh_from_db()
    assert loan.status == "ACTIVE" and loan.closed_at is None
    assert AuditEvent.objects.count() == 2
    assert AuditEvent.objects.get(pk=original.pk).payload == original.payload
    assert ReturnIdempotencyRecord.objects.count() == 1
    UserRole.objects.filter(user=actor).update(role="reader")
    with pytest.raises(PermissionDenied):
        give_back()


@pytest.mark.parametrize("block", ["book", "copy", "LOST", "WRITTEN_OFF", "later", "DAMAGED"])
def test_reversal_guards(block: str) -> None:
    actor = make_user(role="admin")
    loan = make_loan(status="RETURNED", closed_at=timezone.now())
    copy = loan.copy
    if block == "book":
        copy.book.archived_at = timezone.now()
        copy.book.save(update_fields=["archived_at"])
    elif block == "copy":
        copy.archived_at = timezone.now()
        copy.save(update_fields=["archived_at"])
    elif block == "later":
        make_loan(copy=copy, status="RETURNED", closed_at=timezone.now())
    else:
        copy.status = block
        copy.save(update_fields=["status"])
    if block == "DAMAGED":
        assert (
            ops.reverse_return(
                actor, loan_id=loan.pk, reason="error", correlation_id=uuid4()
            ).status
            == "ACTIVE"
        )
        copy.refresh_from_db()
        assert copy.status == "OK"
        assert available_count(copy.book_id) == 0
    else:
        with pytest.raises(CirculationConflictError):
            ops.reverse_return(actor, loan_id=loan.pk, reason="error", correlation_id=uuid4())
        assert not AuditEvent.objects.exists()


def test_guarded_active_and_deactivation() -> None:
    actor = make_user(role="admin")
    loan = make_loan(reader=make_user(is_active=False))
    with pytest.raises(InactiveReaderError):
        ops.issue_loan(
            actor,
            reader_id=loan.reader_id,
            copy_id=make_book_copy().pk,
            due_date=default_due_date(),
            correlation_id=uuid4(),
        )
    with pytest.raises(CirculationConflictError):
        ops.archive_book(actor, loan.copy.book_id, correlation_id=uuid4())
    with pytest.raises(CirculationConflictError):
        ops.archive_book_copy(actor, loan.copy_id, correlation_id=uuid4())
    with pytest.raises(CirculationConflictError):
        ops.transition_book_copy(
            actor, loan.copy_id, target_status="DAMAGED", correlation_id=uuid4()
        )
    assert not AuditEvent.objects.exists()
    ops.return_loan(
        actor, loan_id=loan.pk, copy_status="OK", idempotency_key=uuid4(), correlation_id=uuid4()
    )
    assert AuditEvent.objects.get().action == "loan.returned"


def test_lost_and_later_recovery() -> None:
    actor = make_user(role="librarian")
    loan = make_loan(reader=make_user(is_active=False))
    result = ops.mark_loan_lost(actor, loan_id=loan.pk, correlation_id=uuid4())
    loan.copy.refresh_from_db()
    assert loan.copy.status == "LOST"
    assert result.status == "LOST" and result.closed_at is not None
    assert not active_loans(actor).exists()
    event = AuditEvent.objects.get()
    assert event.action == "loan.lost"
    assert event.payload["copy_status_before"] == "OK"
    assert event.payload["copy_status_after"] == "LOST"
    ops.transition_book_copy(actor, loan.copy_id, target_status="OK", correlation_id=uuid4())
    loan.refresh_from_db()
    assert loan.status == "LOST" and loan.closed_at == result.closed_at
    assert available_count(loan.copy.book_id) == 1
    assert AuditEvent.objects.count() == 2


@pytest.mark.parametrize("operation", ["OK", "DAMAGED", "LOST", "reversal"])
def test_real_recorder_rollback(monkeypatch: pytest.MonkeyPatch, operation: str) -> None:
    actor = make_user(role="admin")
    loan = make_loan()
    key = uuid4()
    if operation == "reversal":
        ops.return_loan(
            actor,
            loan_id=loan.pk,
            copy_status="DAMAGED",
            idempotency_key=key,
            correlation_id=uuid4(),
        )
    loan.refresh_from_db()
    before = (loan.status, loan.closed_at, loan.copy.status)
    original_save = AuditEvent.save

    def fail(event: AuditEvent, *args: object, **kwargs: object) -> None:
        original_save(event, force_insert=True)
        raise RuntimeError("insert failed")

    monkeypatch.setattr(AuditEvent, "save", fail)
    with pytest.raises(RuntimeError, match="insert failed"):
        if operation == "LOST":
            ops.mark_loan_lost(actor, loan_id=loan.pk, correlation_id=uuid4())
        elif operation == "reversal":
            ops.reverse_return(actor, loan_id=loan.pk, reason="error", correlation_id=uuid4())
        else:
            ops.return_loan(
                actor,
                loan_id=loan.pk,
                copy_status=operation,
                idempotency_key=key,
                correlation_id=uuid4(),
            )
    loan.refresh_from_db()
    assert (loan.status, loan.closed_at, loan.copy.status) == before
    assert AuditEvent.objects.count() == int(operation == "reversal")
    assert ReturnIdempotencyRecord.objects.filter(key=key).count() == int(operation == "reversal")


@pytest.mark.parametrize("zone", ["UTC", "Asia/Yekaterinburg", "America/New_York"])
def test_due_date_update(zone: str) -> None:
    issued = datetime(2026, 1, 1, 19, tzinfo=UTC)
    loan = make_loan(issued_at=issued, due_date=date(2026, 1, 2))
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('TimeZone', %s, true)", [zone])
        with pytest.raises(IntegrityError), transaction.atomic():
            Loan.objects.filter(pk=loan.pk).update(due_date=date(2026, 1, 1))
        assert Loan.objects.filter(pk=loan.pk).update(due_date=date(2026, 1, 2)) == 1


def test_guarded_archive_restore_noop_and_audit() -> None:
    actor = make_user(role="librarian")
    reader = make_user(role="reader")
    author = make_author(name="Автор guarded")
    category = make_category(name="Категория guarded")
    book = make_book(
        title="Книга guarded",
        category=category,
        isbn="GUARD-ISBN",
        authors=[author],
    )
    copy = make_book_copy(
        book=book,
        inventory_number="GUARD-COPY-1",
        status="DAMAGED",
    )

    events_before = AuditEvent.objects.count()
    book_archive_cid = uuid4()
    ops.archive_book(actor, book.pk, correlation_id=book_archive_cid)
    book.refresh_from_db()
    assert book.archived_at is not None
    book_archived_at = book.archived_at
    assert [
        (event.action, event.entity_type, event.entity_id, event.payload)
        for event in AuditEvent.objects.filter(correlation_id=book_archive_cid)
    ] == [
        (
            "book.archived",
            "book",
            book.pk,
            {
                "archived_at_before": None,
                "archived_at_after": format_audit_datetime(book_archived_at),
            },
        )
    ]
    assert AuditEvent.objects.count() == events_before + 1

    book_noop_archive_cid = uuid4()
    ops.archive_book(actor, book.pk, correlation_id=book_noop_archive_cid)
    book.refresh_from_db()
    assert book.archived_at == book_archived_at
    assert book.title == "Книга guarded"
    assert book.isbn == "GUARD-ISBN"
    assert int(book.category_id) == int(category.pk)
    assert set(book.authors.values_list("id", flat=True)) == {int(author.pk)}
    assert not AuditEvent.objects.filter(correlation_id=book_noop_archive_cid).exists()
    assert AuditEvent.objects.count() == events_before + 1

    denied_book_archive_cid = uuid4()
    with pytest.raises(PermissionDenied):
        ops.archive_book(reader, book.pk, correlation_id=denied_book_archive_cid)
    assert not AuditEvent.objects.filter(correlation_id=denied_book_archive_cid).exists()
    assert AuditEvent.objects.count() == events_before + 1
    book.refresh_from_db()
    assert book.archived_at == book_archived_at

    book_restore_cid = uuid4()
    ops.restore_book(actor, book.pk, correlation_id=book_restore_cid)
    book.refresh_from_db()
    assert book.archived_at is None
    assert [
        (event.action, event.entity_type, event.entity_id, event.payload)
        for event in AuditEvent.objects.filter(correlation_id=book_restore_cid)
    ] == [
        (
            "book.restored",
            "book",
            book.pk,
            {
                "archived_at_before": format_audit_datetime(book_archived_at),
                "archived_at_after": None,
            },
        )
    ]
    assert AuditEvent.objects.count() == events_before + 2

    book_noop_restore_cid = uuid4()
    ops.restore_book(actor, book.pk, correlation_id=book_noop_restore_cid)
    book.refresh_from_db()
    assert book.archived_at is None
    assert book.title == "Книга guarded"
    assert book.isbn == "GUARD-ISBN"
    assert int(book.category_id) == int(category.pk)
    assert set(book.authors.values_list("id", flat=True)) == {int(author.pk)}
    assert not AuditEvent.objects.filter(correlation_id=book_noop_restore_cid).exists()
    assert AuditEvent.objects.count() == events_before + 2

    denied_book_restore_cid = uuid4()
    with pytest.raises(PermissionDenied):
        ops.restore_book(reader, book.pk, correlation_id=denied_book_restore_cid)
    assert not AuditEvent.objects.filter(correlation_id=denied_book_restore_cid).exists()
    assert AuditEvent.objects.count() == events_before + 2
    book.refresh_from_db()
    assert book.archived_at is None

    copy_archive_cid = uuid4()
    ops.archive_book_copy(actor, copy.pk, correlation_id=copy_archive_cid)
    copy.refresh_from_db()
    assert copy.archived_at is not None
    copy_archived_at = copy.archived_at
    assert [
        (event.action, event.entity_type, event.entity_id, event.payload)
        for event in AuditEvent.objects.filter(correlation_id=copy_archive_cid)
    ] == [
        (
            "book_copy.archived",
            "book_copy",
            copy.pk,
            {
                "archived_at_before": None,
                "archived_at_after": format_audit_datetime(copy_archived_at),
            },
        )
    ]
    assert AuditEvent.objects.count() == events_before + 3

    copy_noop_archive_cid = uuid4()
    ops.archive_book_copy(actor, copy.pk, correlation_id=copy_noop_archive_cid)
    copy.refresh_from_db()
    assert copy.archived_at == copy_archived_at
    assert copy.inventory_number == "GUARD-COPY-1"
    assert copy.status == "DAMAGED"
    assert int(copy.book_id) == int(book.pk)
    assert not AuditEvent.objects.filter(correlation_id=copy_noop_archive_cid).exists()
    assert AuditEvent.objects.count() == events_before + 3

    denied_copy_archive_cid = uuid4()
    with pytest.raises(PermissionDenied):
        ops.archive_book_copy(reader, copy.pk, correlation_id=denied_copy_archive_cid)
    assert not AuditEvent.objects.filter(correlation_id=denied_copy_archive_cid).exists()
    assert AuditEvent.objects.count() == events_before + 3
    copy.refresh_from_db()
    assert copy.archived_at == copy_archived_at

    copy_restore_cid = uuid4()
    ops.restore_book_copy(actor, copy.pk, correlation_id=copy_restore_cid)
    copy.refresh_from_db()
    assert copy.archived_at is None
    assert [
        (event.action, event.entity_type, event.entity_id, event.payload)
        for event in AuditEvent.objects.filter(correlation_id=copy_restore_cid)
    ] == [
        (
            "book_copy.restored",
            "book_copy",
            copy.pk,
            {
                "archived_at_before": format_audit_datetime(copy_archived_at),
                "archived_at_after": None,
            },
        )
    ]
    assert AuditEvent.objects.count() == events_before + 4

    copy_noop_restore_cid = uuid4()
    ops.restore_book_copy(actor, copy.pk, correlation_id=copy_noop_restore_cid)
    copy.refresh_from_db()
    assert copy.archived_at is None
    assert copy.inventory_number == "GUARD-COPY-1"
    assert copy.status == "DAMAGED"
    assert int(copy.book_id) == int(book.pk)
    assert not AuditEvent.objects.filter(correlation_id=copy_noop_restore_cid).exists()
    assert AuditEvent.objects.count() == events_before + 4

    denied_copy_restore_cid = uuid4()
    with pytest.raises(PermissionDenied):
        ops.restore_book_copy(reader, copy.pk, correlation_id=denied_copy_restore_cid)
    assert not AuditEvent.objects.filter(correlation_id=denied_copy_restore_cid).exists()
    assert AuditEvent.objects.count() == events_before + 4
    copy.refresh_from_db()
    assert copy.archived_at is None


def test_guarded_archive_with_active_loan_conflicts_even_in_target_state() -> None:
    actor = make_user(role="librarian")
    reader = make_user(role="reader")
    old_archived_at = datetime(2026, 1, 1, tzinfo=UTC)

    book = make_book(title="Занятая книга")
    make_loan(copy=make_book_copy(book=book), reader=reader)
    Book.objects.filter(pk=book.pk).update(archived_at=old_archived_at)
    book.refresh_from_db()
    events_before = AuditEvent.objects.count()
    book_cid = uuid4()
    with pytest.raises(CirculationConflictError):
        ops.archive_book(actor, book.pk, correlation_id=book_cid)
    assert not AuditEvent.objects.filter(correlation_id=book_cid).exists()
    assert AuditEvent.objects.count() == events_before
    book.refresh_from_db()
    assert book.archived_at == old_archived_at

    copy = make_book_copy(
        book=make_book(title="Книга занятого экземпляра"),
        inventory_number="LOAN-CONFLICT-1",
        archived_at=old_archived_at,
    )
    make_loan(copy=copy, reader=reader)
    events_before = AuditEvent.objects.count()
    copy_cid = uuid4()
    with pytest.raises(CirculationConflictError):
        ops.archive_book_copy(actor, copy.pk, correlation_id=copy_cid)
    assert not AuditEvent.objects.filter(correlation_id=copy_cid).exists()
    assert AuditEvent.objects.count() == events_before
    copy.refresh_from_db()
    assert copy.archived_at == old_archived_at
    assert copy.inventory_number == "LOAN-CONFLICT-1"
    assert copy.status == "OK"


def test_rejected_return_does_not_consume_key() -> None:
    actor = make_user(role="librarian")
    loan = make_loan()
    with pytest.raises(CirculationValidationError):
        ops.return_loan(
            actor,
            loan_id=loan.pk,
            copy_status="LOST",
            idempotency_key=uuid4(),
            correlation_id=uuid4(),
        )
    assert not ReturnIdempotencyRecord.objects.exists()
    assert not AuditEvent.objects.exists()
    loan.refresh_from_db()
    assert loan.status == "ACTIVE"
