from __future__ import annotations

from uuid import uuid4

import pytest

from audit.models import AuditEvent
from catalog.contracts import CatalogConflictError
from catalog.models import BookCopy
from catalog.services import LocalCatalogService
from tests.factories import make_book, make_user
from tests.qa.accounts.helpers import QaFailingAuditRecorder

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

STATUSES = ("OK", "DAMAGED", "LOST", "WRITTEN_OFF")
ALLOWED_PAIRS: frozenset[tuple[str, str]] = frozenset(
    {
        ("OK", "DAMAGED"),
        ("OK", "LOST"),
        ("OK", "WRITTEN_OFF"),
        ("DAMAGED", "OK"),
        ("DAMAGED", "LOST"),
        ("DAMAGED", "WRITTEN_OFF"),
        ("LOST", "OK"),
        ("LOST", "DAMAGED"),
        ("LOST", "WRITTEN_OFF"),
    }
)
REJECTED_PAIRS: frozenset[tuple[str, str]] = frozenset(
    (status_before, status_after)
    for status_before in STATUSES
    for status_after in STATUSES
    if (status_before, status_after) not in ALLOWED_PAIRS
)


def test_inv15_rejected_matrix_covers_written_off_exits_and_self_transitions() -> None:
    assert len(ALLOWED_PAIRS) == 9
    assert {pair for pair in REJECTED_PAIRS if pair[0] == "WRITTEN_OFF"} == {
        ("WRITTEN_OFF", status) for status in STATUSES
    }
    assert {pair for pair in REJECTED_PAIRS if pair[0] == pair[1]} == {
        (status, status) for status in STATUSES
    }


@pytest.mark.parametrize(("status_before", "status_after"), sorted(ALLOWED_PAIRS))
def test_inv15_allowed_transition_persists_and_writes_single_status_audit_event(
    status_before: str,
    status_after: str,
) -> None:
    actor = make_user(role="librarian")
    book = make_book(title=f"Книга перехода {status_before}->{status_after}")
    copy = BookCopy.objects.create(
        book=book,
        inventory_number=f"QA-FSM-{uuid4().hex[:12]}",
        status=status_before,
    )
    correlation_id = uuid4()
    service = LocalCatalogService()
    before_total = AuditEvent.objects.count()

    updated = service.apply_copy_status_transition_local(
        actor,
        int(copy.pk),
        target_status=status_after,
        correlation_id=correlation_id,
    )

    assert int(updated.pk) == int(copy.pk)
    assert updated.status == status_after
    copy.refresh_from_db()
    assert copy.status == status_after

    events = list(AuditEvent.objects.filter(correlation_id=correlation_id))
    assert len(events) == 1
    event = events[0]
    assert event.action == "book_copy.status_changed"
    assert event.entity_type == "book_copy"
    assert event.entity_id == int(copy.pk)
    assert event.actor_id == actor.pk
    assert event.payload == {
        "status_before": status_before,
        "status_after": status_after,
    }
    assert AuditEvent.objects.count() == before_total + 1


@pytest.mark.parametrize(("status_before", "status_after"), sorted(REJECTED_PAIRS))
def test_inv15_rejected_transition_keeps_status_and_writes_no_event(
    status_before: str,
    status_after: str,
) -> None:
    actor = make_user(role="librarian")
    book = make_book(title=f"Отклонённый переход {status_before}->{status_after}")
    copy = BookCopy.objects.create(
        book=book,
        inventory_number=f"QA-FSM-REJ-{uuid4().hex[:12]}",
        status=status_before,
    )
    correlation_id = uuid4()
    service = LocalCatalogService()
    before_total = AuditEvent.objects.count()

    with pytest.raises(CatalogConflictError):
        service.apply_copy_status_transition_local(
            actor,
            int(copy.pk),
            target_status=status_after,
            correlation_id=correlation_id,
        )

    copy.refresh_from_db()
    assert copy.status == status_before
    assert AuditEvent.objects.filter(correlation_id=correlation_id).count() == 0
    assert AuditEvent.objects.count() == before_total


def test_inv15_status_change_rolls_back_when_audit_recorder_fails() -> None:
    actor = make_user(role="librarian")
    book = make_book(title="Книга отката статуса")
    copy = BookCopy.objects.create(
        book=book,
        inventory_number=f"QA-FSM-RB-{uuid4().hex[:12]}",
        status="OK",
    )
    failing = QaFailingAuditRecorder()
    service = LocalCatalogService(recorder=failing)
    before_total = AuditEvent.objects.count()

    with pytest.raises(RuntimeError):
        service.apply_copy_status_transition_local(
            actor,
            int(copy.pk),
            target_status="DAMAGED",
            correlation_id=uuid4(),
        )

    assert failing.calls == 1
    copy.refresh_from_db()
    assert copy.status == "OK"
    assert AuditEvent.objects.count() == before_total
