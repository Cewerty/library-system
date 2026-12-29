from __future__ import annotations

from datetime import date, datetime, timedelta
from uuid import uuid4

import pytest

from accounts.models import User
from audit.contracts import format_audit_datetime
from audit.models import AuditEvent
from catalog.models import Book, BookCopy, Category
from circulation.contracts import CirculationConflictError, CirculationValidationError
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
        title=f"QA-COMP-BOOK-{label}-{uuid4().hex[:8]}",
        category=category,
        isbn="",
    )


def _copy(book: Book, status: str = BookCopy.Status.OK) -> BookCopy:
    return BookCopy.objects.create(
        book=book,
        inventory_number=f"QA-COMP-COPY-{uuid4().hex[:12]}",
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
def test_reverse_return_restores_active_and_copy_strictly_ok_for_ok_and_damaged(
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
    loan = _issue(service, actor, reader, copy, due_date=LOCAL_TODAY)
    key = uuid4()
    first_return = service.return_loan(
        actor,
        loan_id=int(loan.pk),
        copy_status=returned_status,
        idempotency_key=key,
        correlation_id=uuid4(),
    )
    return_event = AuditEvent.objects.get(action="loan.returned")
    return_snapshot = _snapshot_event(return_event)
    record_before = ReturnIdempotencyRecord.objects.get(actor=actor, key=key)
    record_snapshot = (
        int(record_before.pk),
        int(record_before.loan_id),
        record_before.copy_status,
        record_before.closed_at,
        record_before.created_at,
    )
    assert available_count(int(book.pk)) == int(returned_status == BookCopy.Status.OK)

    managed_clock.set_local(datetime(2026, 12, 18, 1, 0, 0, tzinfo=CLUB_TZ))
    reversal_correlation_id = uuid4()
    reversed_loan = service.reverse_return(
        actor,
        loan_id=int(loan.pk),
        reason="  mistaken return  ",
        correlation_id=reversal_correlation_id,
    )

    assert reversed_loan.status == Loan.Status.ACTIVE
    assert reversed_loan.closed_at is None
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert loan.closed_at is None
    assert copy.status == BookCopy.Status.OK
    assert available_count(int(book.pk)) == 0
    assert active_loans(actor).filter(pk=loan.pk).exists()
    assert overdue_loans(actor).filter(pk=loan.pk).exists()

    audit_count_before_reissue = AuditEvent.objects.count()
    with pytest.raises(CirculationConflictError):
        _issue(
            service,
            actor,
            reader,
            copy,
            due_date=managed_clock.local_date() + timedelta(days=14),
        )
    assert AuditEvent.objects.count() == audit_count_before_reissue
    assert copy.status == BookCopy.Status.OK

    reversal_events = list(AuditEvent.objects.filter(action="loan.return_reversal"))
    assert len(reversal_events) == 1
    reversal = reversal_events[0]
    assert reversal.actor_id == actor.pk
    assert reversal.entity_type == "loan"
    assert reversal.entity_id == int(loan.pk)
    assert reversal.correlation_id == reversal_correlation_id
    assert reversal.payload == {
        "reader_id": int(reader.pk),
        "copy_id": int(copy.pk),
        "closed_at_before": format_audit_datetime(first_return.closed_at),
        "reason": "mistaken return",
    }
    assert _snapshot_event(AuditEvent.objects.get(pk=return_event.pk)) == return_snapshot
    record_after = ReturnIdempotencyRecord.objects.get(actor=actor, key=key)
    assert (
        int(record_after.pk),
        int(record_after.loan_id),
        record_after.copy_status,
        record_after.closed_at,
        record_after.created_at,
    ) == record_snapshot
    assert ReturnIdempotencyRecord.objects.count() == 1


@pytest.mark.parametrize("blank_reason", ["", "   ", "\t\n"])
def test_reverse_return_rejects_blank_reason_without_mutation(
    blank_reason: str,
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
    returned = service.return_loan(
        actor,
        loan_id=int(loan.pk),
        copy_status=BookCopy.Status.DAMAGED,
        idempotency_key=key,
        correlation_id=uuid4(),
    )
    loan.refresh_from_db()
    copy.refresh_from_db()
    record = ReturnIdempotencyRecord.objects.get(actor=actor, key=key)
    snapshot = (
        loan.status,
        loan.closed_at,
        copy.status,
        AuditEvent.objects.count(),
        ReturnIdempotencyRecord.objects.count(),
        record.copy_status,
        record.closed_at,
    )
    assert snapshot[0] == Loan.Status.RETURNED
    assert snapshot[1] == returned.closed_at
    assert snapshot[2] == BookCopy.Status.DAMAGED

    with pytest.raises(CirculationValidationError):
        service.reverse_return(
            actor,
            loan_id=int(loan.pk),
            reason=blank_reason,
            correlation_id=uuid4(),
        )

    loan.refresh_from_db()
    copy.refresh_from_db()
    record.refresh_from_db()
    assert (
        loan.status,
        loan.closed_at,
        copy.status,
        AuditEvent.objects.count(),
        ReturnIdempotencyRecord.objects.count(),
        record.copy_status,
        record.closed_at,
    ) == snapshot
    assert not AuditEvent.objects.filter(action="loan.return_reversal").exists()


@pytest.mark.parametrize(
    "scenario",
    ["reissued", "book_archived", "copy_archived", "copy_lost", "copy_written_off"],
)
def test_reverse_return_rejects_blocked_states_without_mutation(
    scenario: str,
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
    book = _book(qa_catalog.category, scenario)
    copy = _copy(book)
    loan = _issue(service, actor, reader, copy)
    service.return_loan(
        actor,
        loan_id=int(loan.pk),
        copy_status=BookCopy.Status.OK,
        idempotency_key=uuid4(),
        correlation_id=uuid4(),
    )

    new_loan: Loan | None = None
    if scenario == "reissued":
        new_loan = _issue(service, actor, qa_identities.r2, copy)
    elif scenario == "book_archived":
        service.archive_book(actor, int(book.pk), correlation_id=uuid4())
    elif scenario == "copy_archived":
        service.archive_book_copy(actor, int(copy.pk), correlation_id=uuid4())
    elif scenario == "copy_lost":
        service.transition_book_copy(
            actor,
            int(copy.pk),
            target_status=BookCopy.Status.LOST,
            correlation_id=uuid4(),
        )
    else:
        service.transition_book_copy(
            actor,
            int(copy.pk),
            target_status=BookCopy.Status.WRITTEN_OFF,
            correlation_id=uuid4(),
        )

    loan.refresh_from_db()
    copy.refresh_from_db()
    book.refresh_from_db()
    if new_loan is not None:
        new_loan.refresh_from_db()
    audit_count = AuditEvent.objects.count()
    reversal_count = AuditEvent.objects.filter(action="loan.return_reversal").count()
    state = (
        loan.status,
        loan.closed_at,
        copy.status,
        copy.archived_at,
        book.archived_at,
        None if new_loan is None else (new_loan.status, new_loan.closed_at),
    )

    with pytest.raises(CirculationConflictError):
        service.reverse_return(
            actor,
            loan_id=int(loan.pk),
            reason="must be rejected",
            correlation_id=uuid4(),
        )

    loan.refresh_from_db()
    copy.refresh_from_db()
    book.refresh_from_db()
    if new_loan is not None:
        new_loan.refresh_from_db()
    assert (
        loan.status,
        loan.closed_at,
        copy.status,
        copy.archived_at,
        book.archived_at,
        None if new_loan is None else (new_loan.status, new_loan.closed_at),
    ) == state
    assert AuditEvent.objects.count() == audit_count
    assert AuditEvent.objects.filter(action="loan.return_reversal").count() == reversal_count


def test_invalid_loan_fsm_transitions_reject_terminal_and_closed_states(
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

    lost_loan = _issue(service, actor, reader, _copy(book))
    service.mark_loan_lost(actor, loan_id=int(lost_loan.pk), correlation_id=uuid4())
    lost_loan.refresh_from_db()
    lost_state = (lost_loan.status, lost_loan.closed_at)
    audit_count = AuditEvent.objects.count()
    with pytest.raises(CirculationConflictError):
        service.return_loan(
            actor,
            loan_id=int(lost_loan.pk),
            copy_status=BookCopy.Status.OK,
            idempotency_key=uuid4(),
            correlation_id=uuid4(),
        )
    with pytest.raises(CirculationConflictError):
        service.cancel_loan(
            actor,
            loan_id=int(lost_loan.pk),
            reason="cannot cancel",
            correlation_id=uuid4(),
        )
    with pytest.raises(CirculationConflictError):
        service.reverse_return(
            actor,
            loan_id=int(lost_loan.pk),
            reason="cannot reverse",
            correlation_id=uuid4(),
        )
    with pytest.raises(CirculationConflictError):
        service.mark_loan_lost(actor, loan_id=int(lost_loan.pk), correlation_id=uuid4())
    lost_loan.refresh_from_db()
    assert (lost_loan.status, lost_loan.closed_at) == lost_state
    assert AuditEvent.objects.count() == audit_count

    cancelled_loan = _issue(service, actor, reader, _copy(book))
    service.cancel_loan(
        actor,
        loan_id=int(cancelled_loan.pk),
        reason="mistake",
        correlation_id=uuid4(),
    )
    cancelled_loan.refresh_from_db()
    cancelled_state = (
        cancelled_loan.status,
        cancelled_loan.closed_at,
        cancelled_loan.cancellation_reason,
    )
    audit_count = AuditEvent.objects.count()
    with pytest.raises(CirculationConflictError):
        service.return_loan(
            actor,
            loan_id=int(cancelled_loan.pk),
            copy_status=BookCopy.Status.OK,
            idempotency_key=uuid4(),
            correlation_id=uuid4(),
        )
    with pytest.raises(CirculationConflictError):
        service.mark_loan_lost(
            actor,
            loan_id=int(cancelled_loan.pk),
            correlation_id=uuid4(),
        )
    with pytest.raises(CirculationConflictError):
        service.cancel_loan(
            actor,
            loan_id=int(cancelled_loan.pk),
            reason="again",
            correlation_id=uuid4(),
        )
    with pytest.raises(CirculationConflictError):
        service.reverse_return(
            actor,
            loan_id=int(cancelled_loan.pk),
            reason="cannot reverse",
            correlation_id=uuid4(),
        )
    cancelled_loan.refresh_from_db()
    assert (
        cancelled_loan.status,
        cancelled_loan.closed_at,
        cancelled_loan.cancellation_reason,
    ) == cancelled_state
    assert AuditEvent.objects.count() == audit_count

    active_loan = _issue(service, actor, reader, _copy(book))
    active_state = (active_loan.status, active_loan.closed_at)
    audit_count = AuditEvent.objects.count()
    with pytest.raises(CirculationConflictError):
        service.reverse_return(
            actor,
            loan_id=int(active_loan.pk),
            reason="not returned",
            correlation_id=uuid4(),
        )
    active_loan.refresh_from_db()
    assert (active_loan.status, active_loan.closed_at) == active_state
    assert AuditEvent.objects.count() == audit_count

    returned_loan = _issue(service, actor, reader, _copy(book))
    service.return_loan(
        actor,
        loan_id=int(returned_loan.pk),
        copy_status=BookCopy.Status.OK,
        idempotency_key=uuid4(),
        correlation_id=uuid4(),
    )
    returned_loan.refresh_from_db()
    returned_state = (returned_loan.status, returned_loan.closed_at)
    audit_count = AuditEvent.objects.count()
    with pytest.raises(CirculationConflictError):
        service.mark_loan_lost(
            actor,
            loan_id=int(returned_loan.pk),
            correlation_id=uuid4(),
        )
    with pytest.raises(CirculationConflictError):
        service.cancel_loan(
            actor,
            loan_id=int(returned_loan.pk),
            reason="cannot cancel",
            correlation_id=uuid4(),
        )
    with pytest.raises(CirculationConflictError):
        service.return_loan(
            actor,
            loan_id=int(returned_loan.pk),
            copy_status=BookCopy.Status.OK,
            idempotency_key=uuid4(),
            correlation_id=uuid4(),
        )
    returned_loan.refresh_from_db()
    assert (returned_loan.status, returned_loan.closed_at) == returned_state
    assert AuditEvent.objects.count() == audit_count
