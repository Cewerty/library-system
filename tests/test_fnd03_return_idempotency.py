from __future__ import annotations

import threading
from datetime import datetime
from uuid import uuid4

import pytest
from django.db import connections
from django.utils import timezone

from audit.contracts import AuditContractError, format_audit_datetime
from audit.recorder import DjangoAuditRecorder
from catalog.models import BookCopy
from circulation.contracts import (
    CirculationConflictError,
    ReturnIdempotencyConflictError,
    ReturnResult,
)
from circulation.idempotency import (
    execute_idempotent_return,
    find_replay_result,
)
from circulation.models import Loan, ReturnIdempotencyRecord
from tests.factories import make_book_copy, make_loan, make_user

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def test_return_idempotency_replay_after_compensation_conflict_and_new_key() -> None:
    actor = make_user(role="librarian")
    reader = make_user()
    copy = make_book_copy()
    loan = make_loan(copy=copy, reader=reader)
    key = uuid4()
    recorder = DjangoAuditRecorder()
    calls = 0

    def apply_return() -> datetime:
        nonlocal calls
        calls += 1
        closed_at = timezone.now()
        previous_copy_status = copy.status
        loan.status = Loan.Status.RETURNED
        loan.closed_at = closed_at
        loan.save(update_fields=["status", "closed_at"])
        copy.status = BookCopy.Status.DAMAGED
        copy.save(update_fields=["status"])
        recorder.record(
            actor=actor,
            action="loan.returned",
            entity_type="loan",
            entity_id=loan.pk,
            correlation_id=uuid4(),
            payload={
                "reader_id": reader.pk,
                "copy_id": copy.pk,
                "closed_at": format_audit_datetime(closed_at),
                "copy_status_before": previous_copy_status,
                "copy_status_after": BookCopy.Status.DAMAGED,
            },
        )
        return closed_at

    first = execute_idempotent_return(
        actor_id=actor.pk,
        key=key,
        loan_id=loan.pk,
        copy_status=BookCopy.Status.DAMAGED,
        apply=apply_return,
    )
    assert first.replayed is False
    assert calls == 1
    assert ReturnIdempotencyRecord.objects.filter(actor=actor, key=key).count() == 1

    # Simulate a later compensation of the returned loan; replay still
    # returns the original saved result and does not call apply again.
    loan.refresh_from_db()
    loan.status = Loan.Status.ACTIVE
    loan.closed_at = None
    loan.save(update_fields=["status", "closed_at"])
    copy.refresh_from_db()
    copy.status = BookCopy.Status.OK
    copy.save(update_fields=["status"])

    replay = execute_idempotent_return(
        actor_id=actor.pk,
        key=key,
        loan_id=loan.pk,
        copy_status=BookCopy.Status.DAMAGED,
        apply=apply_return,
    )
    assert replay.replayed is True
    assert replay.closed_at == first.closed_at
    assert replay.copy_status == "DAMAGED"
    assert calls == 1
    assert ReturnIdempotencyRecord.objects.filter(actor=actor, key=key).count() == 1

    # Same key with different parameters is a conflict.
    with pytest.raises(ReturnIdempotencyConflictError):
        execute_idempotent_return(
            actor_id=actor.pk,
            key=key,
            loan_id=loan.pk,
            copy_status=BookCopy.Status.OK,
            apply=apply_return,
        )
    with pytest.raises(ReturnIdempotencyConflictError):
        execute_idempotent_return(
            actor_id=actor.pk,
            key=key,
            loan_id=make_loan(copy=make_book_copy(), reader=reader).pk,
            copy_status=BookCopy.Status.DAMAGED,
            apply=apply_return,
        )
    assert calls == 1

    # A new key is rejected for an already closed loan.
    assert loan.status == Loan.Status.ACTIVE  # compensated above
    loan.status = Loan.Status.RETURNED
    loan.closed_at = timezone.now()
    loan.save(update_fields=["status", "closed_at"])
    with pytest.raises(CirculationConflictError):
        execute_idempotent_return(
            actor_id=actor.pk,
            key=uuid4(),
            loan_id=loan.pk,
            copy_status=BookCopy.Status.OK,
            apply=apply_return,
        )


def test_rollback_removes_idempotency_record_and_mutation_on_audit_error() -> None:
    actor = make_user(role="librarian")
    reader = make_user()
    copy = make_book_copy()
    loan = make_loan(copy=copy, reader=reader)
    key = uuid4()
    recorder = DjangoAuditRecorder()

    def apply_with_invalid_audit() -> datetime:
        closed_at = timezone.now()
        loan.status = Loan.Status.RETURNED
        loan.closed_at = closed_at
        loan.save(update_fields=["status", "closed_at"])
        # Unknown payload field for loan.returned must abort the transaction.
        recorder.record(
            actor=actor,
            action="loan.returned",
            entity_type="loan",
            entity_id=loan.pk,
            correlation_id=uuid4(),
            payload={"unexpected": "secret"},
        )
        return closed_at

    with pytest.raises(AuditContractError):
        execute_idempotent_return(
            actor_id=actor.pk,
            key=key,
            loan_id=loan.pk,
            copy_status=BookCopy.Status.OK,
            apply=apply_with_invalid_audit,
        )

    loan.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert loan.closed_at is None
    assert not ReturnIdempotencyRecord.objects.filter(actor=actor, key=key).exists()
    assert (
        find_replay_result(
            actor_id=actor.pk,
            key=key,
            loan_id=loan.pk,
            copy_status=BookCopy.Status.OK,
        )
        is None
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_same_key_repeat_has_single_effect() -> None:
    actor = make_user(role="librarian")
    reader = make_user()
    copy = make_book_copy()
    loan = make_loan(copy=copy, reader=reader)
    key = uuid4()
    recorder = DjangoAuditRecorder()
    apply_calls = 0
    apply_lock = threading.Lock()
    barrier = threading.Barrier(2)
    results: list[ReturnResult] = []
    errors: list[BaseException] = []

    def apply_once() -> datetime:
        nonlocal apply_calls
        with apply_lock:
            apply_calls += 1
        closed_at = timezone.now()
        loan_row = Loan.objects.select_for_update().get(pk=loan.pk)
        loan_row.status = Loan.Status.RETURNED
        loan_row.closed_at = closed_at
        loan_row.save(update_fields=["status", "closed_at"])
        copy_row = BookCopy.objects.select_for_update().get(pk=copy.pk)
        copy_row.status = BookCopy.Status.OK
        copy_row.save(update_fields=["status"])
        recorder.record(
            actor=actor,
            action="loan.returned",
            entity_type="loan",
            entity_id=loan.pk,
            correlation_id=uuid4(),
            payload={
                "reader_id": reader.pk,
                "copy_id": copy.pk,
                "closed_at": format_audit_datetime(closed_at),
                "copy_status_before": BookCopy.Status.OK,
                "copy_status_after": BookCopy.Status.OK,
            },
        )
        return closed_at

    def worker() -> None:
        try:
            barrier.wait(timeout=5)
            result = execute_idempotent_return(
                actor_id=actor.pk,
                key=key,
                loan_id=loan.pk,
                copy_status=BookCopy.Status.OK,
                apply=apply_once,
            )
            results.append(result)
        except BaseException as exc:  # pragma: no cover - diagnostics
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
        assert not thread.is_alive()

    assert not errors
    assert len(results) == 2
    assert apply_calls == 1
    assert ReturnIdempotencyRecord.objects.filter(actor=actor, key=key).count() == 1
    assert Loan.objects.get(pk=loan.pk).status == Loan.Status.RETURNED
    closed_values = {result.closed_at for result in results}
    assert len(closed_values) == 1
    replayed_values = sorted(result.replayed for result in results)
    assert replayed_values == [False, True]
