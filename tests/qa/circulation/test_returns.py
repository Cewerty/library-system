from __future__ import annotations

from datetime import date, datetime, timedelta
from uuid import uuid4

import pytest

from accounts.models import User
from audit.contracts import format_audit_datetime
from audit.models import AuditEvent
from catalog.models import Book, BookCopy, Category
from circulation.contracts import (
    CirculationConflictError,
    CirculationValidationError,
    ReturnIdempotencyConflictError,
)
from circulation.models import Loan, ReturnIdempotencyRecord
from circulation.queries import active_loans, available_count, overdue_loans
from circulation.services import CirculationService
from tests.qa.fixtures.catalog import QaCatalog
from tests.qa.fixtures.clocks import CLUB_TZ, ManagedClock
from tests.qa.fixtures.identities import QaIdentities

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

LOCAL_TODAY = date(2026, 12, 17)
LOCAL_NOON = datetime(2026, 12, 17, 12, 0, 0, tzinfo=CLUB_TZ)


def _book(category: Category, label: str) -> Book:
    return Book.objects.create(
        title=f"QA-RETURN-BOOK-{label}-{uuid4().hex[:8]}",
        category=category,
        isbn="",
    )


def _copy(book: Book, status: str = BookCopy.Status.OK) -> BookCopy:
    return BookCopy.objects.create(
        book=book,
        inventory_number=f"QA-RETURN-COPY-{uuid4().hex[:12]}",
        status=status,
    )


def _issue(
    service: CirculationService,
    actor: User,
    reader: User,
    copy: BookCopy,
    due_date: date = LOCAL_TODAY + timedelta(days=14),
) -> Loan:
    return service.issue_loan(
        actor,
        reader_id=int(reader.pk),
        copy_id=int(copy.pk),
        due_date=due_date,
        correlation_id=uuid4(),
    )


def _snapshot_event(event: AuditEvent) -> tuple[object, ...]:
    return (
        int(event.pk),
        event.actor_id,
        event.action,
        event.entity_type,
        event.entity_id,
        event.occurred_at,
        event.correlation_id,
        event.payload,
    )


@pytest.mark.parametrize("returned_status", [BookCopy.Status.OK, BookCopy.Status.DAMAGED])
def test_return_with_ok_and_damaged_sets_closed_at_copy_status_and_audit(
    returned_status: str,
    monkeypatch: pytest.MonkeyPatch,
    managed_clock: ManagedClock,
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    managed_clock.set(LOCAL_NOON)
    managed_clock.patch(monkeypatch)
    service = CirculationService()
    actor = qa_identities.librarian
    reader = qa_identities.r1
    book = _book(qa_catalog.category, returned_status)
    copy = _copy(book)
    loan = _issue(service, actor, reader, copy)
    issue_event = AuditEvent.objects.get(action="loan.issued")
    issue_snapshot = _snapshot_event(issue_event)
    assert available_count(int(book.pk)) == 0

    key = uuid4()
    correlation_id = uuid4()
    result = service.return_loan(
        actor,
        loan_id=int(loan.pk),
        copy_status=returned_status,
        idempotency_key=key,
        correlation_id=correlation_id,
    )

    assert result.loan_id == int(loan.pk)
    assert result.copy_status == returned_status
    assert result.replayed is False
    assert result.closed_at == managed_clock.now()
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert loan.closed_at == result.closed_at
    assert loan.closed_at is not None and loan.closed_at >= loan.issued_at
    assert copy.status == returned_status
    assert available_count(int(book.pk)) == (1 if returned_status == BookCopy.Status.OK else 0)

    returned_events = list(AuditEvent.objects.filter(action="loan.returned"))
    assert len(returned_events) == 1
    event = returned_events[0]
    assert event.actor_id == actor.pk
    assert event.entity_type == "loan"
    assert event.entity_id == int(loan.pk)
    assert event.correlation_id == correlation_id
    assert event.payload == {
        "reader_id": int(reader.pk),
        "copy_id": int(copy.pk),
        "closed_at": format_audit_datetime(result.closed_at),
        "copy_status_before": BookCopy.Status.OK,
        "copy_status_after": returned_status,
    }
    assert _snapshot_event(AuditEvent.objects.get(pk=issue_event.pk)) == issue_snapshot
    record = ReturnIdempotencyRecord.objects.get(actor=actor, key=key)
    assert int(record.loan_id) == int(loan.pk)
    assert record.copy_status == returned_status
    assert record.closed_at == result.closed_at


@pytest.mark.parametrize(
    "invalid_status",
    ["LOST", "WRITTEN_OFF", "OK ", "damaged", "", "DAMAGED "],
)
def test_return_rejects_invalid_copy_status_without_mutation(
    invalid_status: str,
    monkeypatch: pytest.MonkeyPatch,
    managed_clock: ManagedClock,
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    managed_clock.set(LOCAL_NOON)
    managed_clock.patch(monkeypatch)
    service = CirculationService()
    actor = qa_identities.librarian
    reader = qa_identities.r1
    copy = _copy(qa_catalog.book_for_copies)
    loan = _issue(service, actor, reader, copy)

    with pytest.raises(CirculationValidationError):
        service.return_loan(
            actor,
            loan_id=int(loan.pk),
            copy_status=invalid_status,
            idempotency_key=uuid4(),
            correlation_id=uuid4(),
        )

    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert loan.closed_at is None
    assert copy.status == BookCopy.Status.OK
    assert not AuditEvent.objects.filter(action="loan.returned").exists()
    assert not ReturnIdempotencyRecord.objects.exists()


def test_lost_marks_loan_and_copy_and_later_fsm_recovery_keeps_loan_lost(
    monkeypatch: pytest.MonkeyPatch,
    managed_clock: ManagedClock,
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    managed_clock.set(LOCAL_NOON)
    managed_clock.patch(monkeypatch)
    service = CirculationService()
    actor = qa_identities.librarian
    reader = qa_identities.r2
    book = _book(qa_catalog.category, "lost")
    copy = _copy(book)
    loan = _issue(service, actor, reader, copy)
    correlation_id = uuid4()

    lost = service.mark_loan_lost(
        actor,
        loan_id=int(loan.pk),
        correlation_id=correlation_id,
    )
    assert lost.status == Loan.Status.LOST
    assert lost.closed_at == managed_clock.now()
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.LOST
    assert loan.closed_at == managed_clock.now()
    assert copy.status == BookCopy.Status.LOST
    assert available_count(int(book.pk)) == 0
    assert not active_loans(actor).filter(pk=loan.pk).exists()
    assert not overdue_loans(actor).filter(pk=loan.pk).exists()
    lost_event = AuditEvent.objects.get(action="loan.lost")
    assert lost_event.correlation_id == correlation_id
    assert lost_event.payload == {
        "reader_id": int(reader.pk),
        "copy_id": int(copy.pk),
        "closed_at": format_audit_datetime(managed_clock.now()),
        "copy_status_before": BookCopy.Status.OK,
        "copy_status_after": BookCopy.Status.LOST,
    }
    original_closed_at = loan.closed_at

    service.transition_book_copy(
        actor,
        int(copy.pk),
        target_status=BookCopy.Status.OK,
        correlation_id=uuid4(),
    )
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert copy.status == BookCopy.Status.OK
    assert available_count(int(book.pk)) == 1
    assert loan.status == Loan.Status.LOST
    assert loan.closed_at == original_closed_at
    assert not active_loans(actor).filter(pk=loan.pk).exists()
    assert not overdue_loans(actor).filter(pk=loan.pk).exists()


def test_cancel_requires_nonempty_reason_keeps_copy_ok_and_preserves_issue_audit(
    monkeypatch: pytest.MonkeyPatch,
    managed_clock: ManagedClock,
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    managed_clock.set(LOCAL_NOON)
    managed_clock.patch(monkeypatch)
    service = CirculationService()
    actor = qa_identities.librarian
    reader = qa_identities.r1
    book = _book(qa_catalog.category, "cancel")
    copy = _copy(book)
    loan = _issue(service, actor, reader, copy)
    issue_event = AuditEvent.objects.get(action="loan.issued")
    issue_snapshot = _snapshot_event(issue_event)
    original_issued_at = loan.issued_at
    assert available_count(int(book.pk)) == 0

    for blank_reason in ("", "   ", "\t\n"):
        with pytest.raises(CirculationValidationError):
            service.cancel_loan(
                actor,
                loan_id=int(loan.pk),
                reason=blank_reason,
                correlation_id=uuid4(),
            )
        loan.refresh_from_db()
        assert loan.status == Loan.Status.ACTIVE
        assert loan.closed_at is None
        assert loan.cancellation_reason is None
        assert loan.issued_at == original_issued_at
        assert available_count(int(book.pk)) == 0
        assert not AuditEvent.objects.filter(action="loan.cancelled").exists()

    correlation_id = uuid4()
    cancelled = service.cancel_loan(
        actor,
        loan_id=int(loan.pk),
        reason="  operator mistake  ",
        correlation_id=correlation_id,
    )
    assert cancelled.status == Loan.Status.CANCELLED
    assert cancelled.cancellation_reason == "operator mistake"
    assert cancelled.closed_at == managed_clock.now()
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.CANCELLED
    assert loan.cancellation_reason == "operator mistake"
    assert loan.issued_at == original_issued_at
    assert copy.status == BookCopy.Status.OK
    assert available_count(int(book.pk)) == 1
    assert not active_loans(actor).filter(pk=loan.pk).exists()
    assert not overdue_loans(actor).filter(pk=loan.pk).exists()

    cancelled_events = list(AuditEvent.objects.filter(action="loan.cancelled"))
    assert len(cancelled_events) == 1
    cancelled_event = cancelled_events[0]
    assert cancelled_event.actor_id == actor.pk
    assert cancelled_event.entity_id == int(loan.pk)
    assert cancelled_event.correlation_id == correlation_id
    assert cancelled_event.payload == {
        "reader_id": int(reader.pk),
        "copy_id": int(copy.pk),
        "closed_at": format_audit_datetime(managed_clock.now()),
        "reason": "operator mistake",
    }
    assert _snapshot_event(AuditEvent.objects.get(pk=issue_event.pk)) == issue_snapshot

    snapshot = (loan.status, loan.closed_at, loan.cancellation_reason)
    with pytest.raises(CirculationConflictError):
        service.cancel_loan(
            actor,
            loan_id=int(loan.pk),
            reason="again",
            correlation_id=uuid4(),
        )
    loan.refresh_from_db()
    assert (loan.status, loan.closed_at, loan.cancellation_reason) == snapshot
    assert AuditEvent.objects.filter(action="loan.cancelled").count() == 1


def test_return_idempotency_replay_returns_exact_original_closed_at(
    monkeypatch: pytest.MonkeyPatch,
    managed_clock: ManagedClock,
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    managed_clock.set(LOCAL_NOON)
    managed_clock.patch(monkeypatch)
    service = CirculationService()
    actor = qa_identities.librarian
    reader = qa_identities.r1
    copy = _copy(qa_catalog.book_for_copies)
    loan = _issue(service, actor, reader, copy)
    key = uuid4()

    first = service.return_loan(
        actor,
        loan_id=int(loan.pk),
        copy_status=BookCopy.Status.OK,
        idempotency_key=key,
        correlation_id=uuid4(),
    )
    assert first.replayed is False
    original_closed_at = first.closed_at
    assert original_closed_at == managed_clock.now()

    managed_clock.advance(timedelta(hours=2))
    replay = service.return_loan(
        actor,
        loan_id=int(loan.pk),
        copy_status=BookCopy.Status.OK,
        idempotency_key=key,
        correlation_id=uuid4(),
    )

    assert replay.replayed is True
    assert replay.loan_id == int(loan.pk)
    assert replay.copy_status == BookCopy.Status.OK
    assert replay.closed_at == original_closed_at
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert loan.closed_at == original_closed_at
    assert copy.status == BookCopy.Status.OK
    assert AuditEvent.objects.filter(action="loan.returned").count() == 1
    assert ReturnIdempotencyRecord.objects.filter(actor=actor, key=key).count() == 1


def test_return_idempotency_conflicts_and_new_key_on_returned_loan(
    monkeypatch: pytest.MonkeyPatch,
    managed_clock: ManagedClock,
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    managed_clock.set(LOCAL_NOON)
    managed_clock.patch(monkeypatch)
    service = CirculationService()
    actor = qa_identities.librarian
    reader = qa_identities.r1
    book = qa_catalog.book_for_copies
    first_loan = _issue(service, actor, reader, _copy(book))
    second_loan = _issue(service, actor, reader, _copy(book))
    key = uuid4()
    first = service.return_loan(
        actor,
        loan_id=int(first_loan.pk),
        copy_status=BookCopy.Status.OK,
        idempotency_key=key,
        correlation_id=uuid4(),
    )
    first_loan.refresh_from_db()
    first_copy = first_loan.copy
    first_copy.refresh_from_db()
    snapshot = (
        first_loan.status,
        first_loan.closed_at,
        first_copy.status,
        AuditEvent.objects.count(),
        ReturnIdempotencyRecord.objects.count(),
    )

    with pytest.raises(ReturnIdempotencyConflictError):
        service.return_loan(
            actor,
            loan_id=int(first_loan.pk),
            copy_status=BookCopy.Status.DAMAGED,
            idempotency_key=key,
            correlation_id=uuid4(),
        )
    with pytest.raises(ReturnIdempotencyConflictError):
        service.return_loan(
            actor,
            loan_id=int(second_loan.pk),
            copy_status=BookCopy.Status.OK,
            idempotency_key=key,
            correlation_id=uuid4(),
        )
    second_loan.refresh_from_db()
    assert second_loan.status == Loan.Status.ACTIVE
    first_loan.refresh_from_db()
    first_copy.refresh_from_db()
    assert (
        first_loan.status,
        first_loan.closed_at,
        first_copy.status,
        AuditEvent.objects.count(),
        ReturnIdempotencyRecord.objects.count(),
    ) == snapshot

    with pytest.raises(CirculationConflictError) as exc_info:
        service.return_loan(
            actor,
            loan_id=int(first_loan.pk),
            copy_status=BookCopy.Status.OK,
            idempotency_key=uuid4(),
            correlation_id=uuid4(),
        )
    assert not isinstance(exc_info.value, ReturnIdempotencyConflictError)
    first_loan.refresh_from_db()
    first_copy.refresh_from_db()
    assert (
        first_loan.status,
        first_loan.closed_at,
        first_copy.status,
        AuditEvent.objects.count(),
        ReturnIdempotencyRecord.objects.count(),
    ) == snapshot
    assert first.closed_at == first_loan.closed_at
    assert AuditEvent.objects.filter(action="loan.returned").count() == 1


def test_idempotency_replay_after_compensation_does_not_touch_active_loan_and_new_key_returns(
    monkeypatch: pytest.MonkeyPatch,
    managed_clock: ManagedClock,
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    managed_clock.set(LOCAL_NOON)
    managed_clock.patch(monkeypatch)
    service = CirculationService()
    actor = qa_identities.librarian
    reader = qa_identities.r1
    book = qa_catalog.book_for_copies
    copy = _copy(book)
    loan = _issue(service, actor, reader, copy)
    old_key = uuid4()

    original_return = service.return_loan(
        actor,
        loan_id=int(loan.pk),
        copy_status=BookCopy.Status.DAMAGED,
        idempotency_key=old_key,
        correlation_id=uuid4(),
    )
    managed_clock.advance(timedelta(hours=1))
    service.reverse_return(
        actor,
        loan_id=int(loan.pk),
        reason="mistaken damaged return",
        correlation_id=uuid4(),
    )
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert loan.closed_at is None
    assert copy.status == BookCopy.Status.OK
    audit_count_before_replay = AuditEvent.objects.count()
    assert audit_count_before_replay == 3

    managed_clock.advance(timedelta(hours=1))
    replay = service.return_loan(
        actor,
        loan_id=int(loan.pk),
        copy_status=BookCopy.Status.DAMAGED,
        idempotency_key=old_key,
        correlation_id=uuid4(),
    )
    assert replay.replayed is True
    assert replay.closed_at == original_return.closed_at
    assert replay.copy_status == BookCopy.Status.DAMAGED
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert loan.closed_at is None
    assert copy.status == BookCopy.Status.OK
    assert AuditEvent.objects.count() == audit_count_before_replay
    assert ReturnIdempotencyRecord.objects.filter(actor=actor, key=old_key).count() == 1

    new_key = uuid4()
    new_status = BookCopy.Status.OK
    new_closed_at = managed_clock.now()
    new_return = service.return_loan(
        actor,
        loan_id=int(loan.pk),
        copy_status=new_status,
        idempotency_key=new_key,
        correlation_id=uuid4(),
    )
    assert new_return.replayed is False
    assert new_return.closed_at == new_closed_at
    assert new_return.closed_at > original_return.closed_at
    assert new_return.copy_status == new_status
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert loan.closed_at == new_closed_at
    assert copy.status == new_status
    assert AuditEvent.objects.filter(action="loan.returned").count() == 2
    assert ReturnIdempotencyRecord.objects.filter(actor=actor).count() == 2

    replay_again = service.return_loan(
        actor,
        loan_id=int(loan.pk),
        copy_status=BookCopy.Status.DAMAGED,
        idempotency_key=old_key,
        correlation_id=uuid4(),
    )
    assert replay_again.replayed is True
    assert replay_again.closed_at == original_return.closed_at
    loan.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert loan.closed_at == new_closed_at
