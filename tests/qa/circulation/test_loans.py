from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest

from accounts.models import User
from audit.models import AuditEvent
from catalog.models import Book, BookCopy
from circulation.contracts import OverdueLoanBlockError
from circulation.models import Loan
from circulation.queries import (
    active_loans,
    default_due_date,
    overdue_loans,
    own_loans,
)
from circulation.services import CirculationService
from tests.qa.fixtures.catalog import QaCatalog
from tests.qa.fixtures.clocks import CLUB_TZ, ManagedClock
from tests.qa.fixtures.identities import QaIdentities

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

LOCAL_TODAY = date(2026, 12, 17)
LOCAL_NOON = datetime(2026, 12, 17, 12, 0, 0, tzinfo=CLUB_TZ)


def _copy(book: Book, status: str = BookCopy.Status.OK) -> BookCopy:
    return BookCopy.objects.create(
        book=book,
        inventory_number=f"QA-LOAN-COPY-{uuid4().hex[:12]}",
        status=status,
    )


def _issue(
    service: CirculationService,
    actor: User,
    reader: User,
    copy: BookCopy,
    due_date: date,
) -> Loan:
    return service.issue_loan(
        actor,
        reader_id=int(reader.pk),
        copy_id=int(copy.pk),
        due_date=due_date,
        correlation_id=uuid4(),
    )


def _direct_loan(
    reader: User,
    copy: BookCopy,
    *,
    issued_at: datetime,
    due_date: date,
    status: str = Loan.Status.ACTIVE,
    closed_at: datetime | None = None,
    cancellation_reason: str | None = None,
) -> Loan:
    return Loan.objects.create(
        reader=reader,
        copy=copy,
        issued_at=issued_at,
        due_date=due_date,
        status=status,
        closed_at=closed_at,
        cancellation_reason=cancellation_reason,
    )


def test_default_due_date_is_fourteen_calendar_days_in_club_timezone(
    monkeypatch: pytest.MonkeyPatch,
    managed_clock: ManagedClock,
) -> None:
    managed_clock.set_local(datetime(2026, 12, 17, 23, 59, 59, tzinfo=CLUB_TZ))
    managed_clock.patch(monkeypatch)
    assert default_due_date() == date(2026, 12, 31)

    managed_clock.set_local(datetime(2026, 12, 18, 0, 0, 0, tzinfo=CLUB_TZ))
    assert default_due_date() == date(2027, 1, 1)

    # UTC is still 17 December while the club local date is already 18 December.
    managed_clock.set(datetime(2026, 12, 17, 20, 0, 0, tzinfo=UTC))
    assert managed_clock.local_date() == date(2026, 12, 18)
    assert default_due_date() == date(2027, 1, 1)


def test_issue_loan_without_overdue_has_no_concurrent_loan_limit(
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

    issued: list[Loan] = []
    for _ in range(5):
        copy = _copy(book)
        issued.append(_issue(service, actor, reader, copy, LOCAL_TODAY))

    assert len(issued) == 5
    assert len({int(loan.copy_id) for loan in issued}) == 5
    active = list(Loan.objects.filter(reader=reader, status=Loan.Status.ACTIVE))
    assert {int(loan.pk) for loan in active} == {int(loan.pk) for loan in issued}
    assert active_loans(actor).count() == 5
    assert not overdue_loans(actor).exists()
    assert AuditEvent.objects.filter(action="loan.issued").count() == 5
    assert all(not view.is_overdue for view in own_loans(int(reader.pk)))


def test_overdue_active_loan_blocks_issue_until_last_overdue_is_closed(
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
    issued_base = managed_clock.now() - timedelta(days=5)

    first_overdue = _direct_loan(
        reader,
        _copy(book),
        issued_at=issued_base,
        due_date=LOCAL_TODAY - timedelta(days=1),
    )
    second_overdue = _direct_loan(
        reader,
        _copy(book),
        issued_at=issued_base,
        due_date=LOCAL_TODAY - timedelta(days=2),
    )
    free_copy = _copy(book)

    with pytest.raises(OverdueLoanBlockError):
        _issue(service, actor, reader, free_copy, LOCAL_TODAY + timedelta(days=14))
    assert Loan.objects.filter(reader=reader).count() == 2
    assert AuditEvent.objects.filter(action="loan.issued").count() == 0

    service.return_loan(
        actor,
        loan_id=int(first_overdue.pk),
        copy_status=BookCopy.Status.OK,
        idempotency_key=uuid4(),
        correlation_id=uuid4(),
    )
    assert Loan.objects.filter(reader=reader, status=Loan.Status.ACTIVE).count() == 1
    with pytest.raises(OverdueLoanBlockError):
        _issue(service, actor, reader, free_copy, LOCAL_TODAY + timedelta(days=14))
    assert Loan.objects.filter(reader=reader).count() == 2
    assert AuditEvent.objects.filter(action="loan.issued").count() == 0

    service.mark_loan_lost(actor, loan_id=int(second_overdue.pk), correlation_id=uuid4())
    assert not overdue_loans(actor).exists()
    issued = _issue(service, actor, reader, free_copy, LOCAL_TODAY + timedelta(days=14))
    assert issued.status == Loan.Status.ACTIVE
    assert Loan.objects.filter(reader=reader, status=Loan.Status.ACTIVE).count() == 1
    assert AuditEvent.objects.filter(action="loan.issued").count() == 1


def test_overdue_boundary_at_midnight_is_dynamic_and_closed_loans_are_excluded(
    monkeypatch: pytest.MonkeyPatch,
    managed_clock: ManagedClock,
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    managed_clock.set_local(datetime(2026, 12, 17, 23, 59, 59, tzinfo=CLUB_TZ))
    managed_clock.patch(monkeypatch)
    service = CirculationService()
    actor = qa_identities.librarian
    reader = qa_identities.r1
    book = qa_catalog.book_for_copies
    issued_base = datetime(2026, 12, 10, 10, 0, 0, tzinfo=CLUB_TZ)

    current = _issue(service, actor, reader, _copy(book), LOCAL_TODAY)
    returned = _direct_loan(
        reader,
        _copy(book),
        issued_at=issued_base,
        due_date=LOCAL_TODAY - timedelta(days=1),
        status=Loan.Status.RETURNED,
        closed_at=issued_base + timedelta(days=1),
    )
    lost = _direct_loan(
        reader,
        _copy(book, BookCopy.Status.LOST),
        issued_at=issued_base,
        due_date=LOCAL_TODAY - timedelta(days=1),
        status=Loan.Status.LOST,
        closed_at=issued_base + timedelta(days=2),
    )
    cancelled = _direct_loan(
        reader,
        _copy(book),
        issued_at=issued_base,
        due_date=LOCAL_TODAY - timedelta(days=1),
        status=Loan.Status.CANCELLED,
        closed_at=issued_base + timedelta(days=1),
        cancellation_reason="QA cancellation",
    )
    closed = (returned, lost, cancelled)

    assert set(active_loans(actor).values_list("pk", flat=True)) == {int(current.pk)}
    assert not overdue_loans(actor).exists()
    before_views = {view.loan_id: view for view in own_loans(int(reader.pk))}
    assert before_views[int(current.pk)].is_overdue is False

    managed_clock.set_local(datetime(2026, 12, 18, 0, 0, 0, tzinfo=CLUB_TZ))
    current.refresh_from_db()
    assert current.status == Loan.Status.ACTIVE
    assert current.closed_at is None
    assert current.due_date == LOCAL_TODAY

    active_ids = set(active_loans(actor).values_list("pk", flat=True))
    overdue_ids = set(overdue_loans(actor).values_list("pk", flat=True))
    assert active_ids == {int(current.pk)}
    assert overdue_ids == {int(current.pk)}
    assert int(current.pk) in active_ids
    assert int(current.pk) in overdue_ids
    for closed_loan in closed:
        assert int(closed_loan.pk) not in active_ids
        assert int(closed_loan.pk) not in overdue_ids

    after_views = {view.loan_id: view for view in own_loans(int(reader.pk))}
    assert after_views[int(current.pk)].is_overdue is True
    assert after_views[int(current.pk)].status == Loan.Status.ACTIVE
    for closed_loan in closed:
        assert after_views[int(closed_loan.pk)].is_overdue is False
    assert Loan.objects.filter(status=Loan.Status.ACTIVE).count() == 1


def test_closed_loans_with_past_due_date_do_not_block_new_issue(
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
    issued_base = managed_clock.now() - timedelta(days=10)
    past_due = LOCAL_TODAY - timedelta(days=1)

    for status, reason, copy_status in (
        (Loan.Status.RETURNED, None, BookCopy.Status.OK),
        (Loan.Status.LOST, None, BookCopy.Status.LOST),
        (Loan.Status.CANCELLED, "QA cancellation", BookCopy.Status.OK),
    ):
        _direct_loan(
            reader,
            _copy(book, copy_status),
            issued_at=issued_base,
            due_date=past_due,
            status=status,
            closed_at=issued_base + timedelta(days=1),
            cancellation_reason=reason,
        )

    assert not active_loans(actor).exists()
    assert not overdue_loans(actor).exists()
    issued = _issue(
        service,
        actor,
        reader,
        _copy(book),
        LOCAL_TODAY + timedelta(days=14),
    )
    assert issued.status == Loan.Status.ACTIVE
    assert list(active_loans(actor).values_list("pk", flat=True)) == [int(issued.pk)]
