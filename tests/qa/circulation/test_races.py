from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from django.utils import timezone

from accounts.models import User
from accounts.services import DjangoUserAccessService
from audit.models import AuditEvent
from catalog.models import BookCopy
from circulation.constants import CLUB_TZ
from circulation.contracts import ReturnResult
from circulation.models import Loan, ReturnIdempotencyRecord
from circulation.queries import default_due_date
from circulation.services import CirculationService
from tests.qa.accounts.helpers import make_qa_user
from tests.qa.conftest import ConcurrencyHarness
from tests.qa.fixtures.catalog import QaCatalog
from tests.qa.fixtures.identities import QaIdentities
from tests.qa.fixtures.loans import QaLoans

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]


def _copy(book_id: int) -> BookCopy:
    from catalog.models import Book

    return BookCopy.objects.create(
        book=Book.objects.get(pk=book_id),
        inventory_number=f"QA-RACE-{uuid4().hex[:14]}",
        status=BookCopy.Status.OK,
    )


def test_ac_circ_02_concurrent_issue_same_copy_has_one_winner(
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
    concurrency_harness: ConcurrencyHarness,
) -> None:
    actor_pk = int(qa_identities.librarian.pk)
    copy = _copy(int(qa_catalog.book_for_copies.pk))
    due = default_due_date()

    def issue(reader_id: int) -> Loan:
        actor = User.objects.get(pk=actor_pk)
        return CirculationService().issue_loan(
            actor,
            reader_id=reader_id,
            copy_id=int(copy.pk),
            due_date=due,
            correlation_id=uuid4(),
        )

    left, right = concurrency_harness.run_pair(
        lambda: issue(int(qa_identities.r1.pk)),
        lambda: issue(int(qa_identities.r2.pk)),
    )
    successes = [worker for worker in (left, right) if worker.error_type is None]
    failures = [worker for worker in (left, right) if worker.error_type is not None]
    assert len(successes) == 1
    assert len(failures) == 1
    assert failures[0].error_type == "CirculationConflictError"
    winner = successes[0]
    assert isinstance(winner.value, Loan)
    loan = Loan.objects.get(status=Loan.Status.ACTIVE)
    assert int(winner.value.pk) == int(loan.pk)
    assert int(loan.copy_id) == int(copy.pk)
    assert Loan.objects.count() == 1
    event = AuditEvent.objects.get(action="loan.issued")
    assert int(event.entity_id) == int(loan.pk)


def test_ac_circ_13_concurrent_same_idempotency_key_single_effect(
    qa_identities: QaIdentities,
    qa_loans: QaLoans,
    concurrency_harness: ConcurrencyHarness,
) -> None:
    actor_pk = int(qa_identities.admin.pk)
    loan = qa_loans.active
    key = uuid4()

    def close() -> ReturnResult:
        actor = User.objects.get(pk=actor_pk)
        return CirculationService().return_loan(
            actor,
            loan_id=int(loan.pk),
            copy_status=BookCopy.Status.OK,
            idempotency_key=key,
            correlation_id=uuid4(),
        )

    left, right = concurrency_harness.run_pair(close, close)
    assert left.error_type is None and right.error_type is None, (left, right)
    assert isinstance(left.value, ReturnResult) and isinstance(right.value, ReturnResult)
    assert int(left.value.loan_id) == int(right.value.loan_id) == int(loan.pk)
    assert left.value.closed_at == right.value.closed_at
    assert left.value.copy_status == right.value.copy_status == BookCopy.Status.OK
    assert sorted([left.value.replayed, right.value.replayed]) == [False, True]

    loan.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert loan.closed_at == left.value.closed_at
    records = list(ReturnIdempotencyRecord.objects.filter(actor_id=actor_pk, key=key))
    assert len(records) == 1
    assert records[0].closed_at == loan.closed_at
    events = list(AuditEvent.objects.filter(action="loan.returned"))
    assert len(events) == 1
    assert int(events[0].entity_id) == int(loan.pk)


def test_qa_nfr_01_last_overdue_return_against_issue_is_serializable(
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
    concurrency_harness: ConcurrencyHarness,
) -> None:
    actor_pk = int(qa_identities.admin.pk)
    reader = qa_identities.r1
    now = timezone.now()
    overdue_copy = _copy(int(qa_catalog.book_for_copies.pk))
    overdue_loan = Loan.objects.create(
        copy=overdue_copy,
        reader=reader,
        issued_at=now - timedelta(days=3),
        due_date=now.astimezone(CLUB_TZ).date() - timedelta(days=1),
        status=Loan.Status.ACTIVE,
        closed_at=None,
    )
    free_copy = _copy(int(qa_catalog.book_for_copies.pk))
    due = default_due_date()

    def close_overdue() -> ReturnResult:
        actor = User.objects.get(pk=actor_pk)
        return CirculationService().return_loan(
            actor,
            loan_id=int(overdue_loan.pk),
            copy_status=BookCopy.Status.OK,
            idempotency_key=uuid4(),
            correlation_id=uuid4(),
        )

    def issue_new() -> Loan:
        actor = User.objects.get(pk=actor_pk)
        return CirculationService().issue_loan(
            actor,
            reader_id=int(reader.pk),
            copy_id=int(free_copy.pk),
            due_date=due,
            correlation_id=uuid4(),
        )

    returned, issued = concurrency_harness.run_pair(close_overdue, issue_new)
    assert returned.error_type is None
    assert isinstance(returned.value, ReturnResult)
    overdue_loan.refresh_from_db()
    assert overdue_loan.status == Loan.Status.RETURNED
    assert overdue_loan.closed_at is not None
    if issued.error_type is not None:
        assert issued.error_type == "OverdueLoanBlockError"
        assert not Loan.objects.filter(copy=free_copy, status=Loan.Status.ACTIVE).exists()
        assert AuditEvent.objects.filter(action="loan.issued").count() == 0
    else:
        assert isinstance(issued.value, Loan)
        assert Loan.objects.get(copy=free_copy, status=Loan.Status.ACTIVE).pk == issued.value.pk
        assert AuditEvent.objects.filter(action="loan.issued").count() == 1
    assert AuditEvent.objects.filter(action="loan.returned").count() == 1
    assert Loan.objects.filter(status=Loan.Status.ACTIVE).count() == int(issued.error_type is None)


def test_qa_nfr_01_issue_against_archive_has_no_partial_effects(
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
    concurrency_harness: ConcurrencyHarness,
) -> None:
    librarian_pk = int(qa_identities.librarian.pk)
    reader_pk = int(qa_identities.r2.pk)
    due = default_due_date()
    book = qa_catalog.book_without_authors
    copy = _copy(int(book.pk))

    def archive() -> None:
        actor = User.objects.get(pk=librarian_pk)
        CirculationService().archive_book(actor, int(book.pk), correlation_id=uuid4())

    def issue() -> Loan:
        actor = User.objects.get(pk=librarian_pk)
        return CirculationService().issue_loan(
            actor,
            reader_id=reader_pk,
            copy_id=int(copy.pk),
            due_date=due,
            correlation_id=uuid4(),
        )

    archived, issued = concurrency_harness.run_pair(archive, issue)
    book.refresh_from_db()
    events = list(AuditEvent.objects.filter(entity_type="book", entity_id=int(book.pk))) + list(
        AuditEvent.objects.filter(entity_type="loan")
    )
    if archived.error_type is None:
        assert book.archived_at is not None
        assert issued.error_type == "CirculationConflictError"
        assert not Loan.objects.exists()
        assert [event.action for event in events] == ["book.archived"]
    else:
        assert archived.error_type == "CirculationConflictError"
        assert book.archived_at is None
        assert isinstance(issued.value, Loan)
        assert Loan.objects.get(status=Loan.Status.ACTIVE).pk == issued.value.pk
        assert [event.action for event in events] == ["loan.issued"]
    assert len(events) == 1


def test_qa_nfr_01_issue_against_deactivation_has_no_partial_effects(
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
    concurrency_harness: ConcurrencyHarness,
) -> None:
    admin_pk = int(qa_identities.admin.pk)
    due = default_due_date()
    reader = make_qa_user(
        username=f"qa_race_reader_{uuid4().hex[:10]}",
        role="reader",
    )
    copy = _copy(int(qa_catalog.book_for_copies.pk))

    def deactivate() -> User:
        actor = User.objects.get(pk=admin_pk)
        return DjangoUserAccessService().deactivate_user(
            actor,
            int(reader.pk),
            correlation_id=uuid4(),
        )

    def issue() -> Loan:
        actor = User.objects.get(pk=admin_pk)
        return CirculationService().issue_loan(
            actor,
            reader_id=int(reader.pk),
            copy_id=int(copy.pk),
            due_date=due,
            correlation_id=uuid4(),
        )

    deactivated, issued = concurrency_harness.run_pair(deactivate, issue)
    reader.refresh_from_db()
    assert deactivated.error_type is None
    assert isinstance(deactivated.value, User)
    assert reader.is_active is False
    assert reader.auth_version == 1
    deactivated_events = AuditEvent.objects.filter(
        action="user.deactivated", entity_type="user", entity_id=int(reader.pk)
    )
    issued_events = AuditEvent.objects.filter(action="loan.issued", entity_type="loan")
    assert deactivated_events.count() == 1
    if issued.error_type is None:
        assert isinstance(issued.value, Loan)
        assert issued_events.count() == 1
        assert Loan.objects.filter(copy=copy, status=Loan.Status.ACTIVE).count() == 1
    else:
        assert issued.error_type == "InactiveReaderError"
        assert issued_events.count() == 0
        assert not Loan.objects.filter(copy=copy).exists()
