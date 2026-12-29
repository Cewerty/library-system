from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from django.db import IntegrityError, transaction

from circulation.contracts import (
    CirculationConflictError,
    CirculationNotFoundError,
    CirculationValidationError,
    ReturnIdempotencyConflictError,
    ReturnResult,
)
from circulation.models import Loan, ReturnIdempotencyRecord

_VALID_RETURN_COPY_STATUSES = frozenset({"OK", "DAMAGED"})


def find_replay_result(
    *,
    actor_id: int,
    key: UUID,
    loan_id: int,
    copy_status: str,
) -> ReturnResult | None:
    """Return saved result for the same (actor, key) and parameters.

    Raises ReturnIdempotencyConflictError when the same actor+key was saved
    with a different loan_id or copy_status.
    """

    record = ReturnIdempotencyRecord.objects.filter(actor_id=actor_id, key=key).first()
    if record is None:
        return None
    if record.loan_id != loan_id or record.copy_status != copy_status:
        raise ReturnIdempotencyConflictError(
            "idempotency key was already used with different return parameters"
        )
    return ReturnResult(
        loan_id=int(record.loan_id),
        closed_at=record.closed_at,
        copy_status=record.copy_status,
        replayed=True,
    )


def save_return_result(
    *,
    actor_id: int,
    key: UUID,
    loan_id: int,
    copy_status: str,
    closed_at: datetime,
) -> ReturnIdempotencyRecord:
    """Persist a successful return result inside the caller's transaction."""

    if copy_status not in _VALID_RETURN_COPY_STATUSES:
        raise CirculationValidationError("return copy_status must be OK or DAMAGED")
    return ReturnIdempotencyRecord.objects.create(
        actor_id=actor_id,
        key=key,
        loan_id=loan_id,
        copy_status=copy_status,
        closed_at=closed_at,
    )


def execute_idempotent_return(
    *,
    actor_id: int,
    key: UUID,
    loan_id: int,
    copy_status: str,
    apply: Callable[[], datetime],
) -> ReturnResult:
    """Execute a return effect once per (actor_id, key) (ADR-0015 contract).

    Locking contract (ADR-0007): this helper locks the existing Loan row via
    ``select_for_update()`` inside its transaction. Therefore the full FEAT-03
    guarded return service MUST, in the same outer ``transaction.atomic()``,
    lock in order ``User читателя -> Book -> BookCopy`` BEFORE calling this
    helper; the helper then takes the existing Loan last, preserving
    ``User -> Book -> BookCopy -> Loan``. The ``apply`` callback must not
    acquire any of those row locks and must not open a separate transaction;
    it only performs the Loan/BookCopy mutation and AuditEvent on the
    already-locked/prepared objects and returns the original ``closed_at``.

    This helper owns:
    - serialization on the existing Loan row after the caller's earlier locks;
    - replay of saved (actor_id, key) with same typed parameters, including
      after the Loan/BookCopy were compensated, without calling apply;
    - conflict for reused key with different parameters;
    - rejection of a new key when the Loan is not ACTIVE (for example already
      RETURNED);
    - atomic save of the key/result with the callback effect and audit;
      rollback removes the record.
    """

    if copy_status not in _VALID_RETURN_COPY_STATUSES:
        raise CirculationValidationError("return copy_status must be OK or DAMAGED")
    try:
        with transaction.atomic():
            loan = Loan.objects.select_for_update().filter(pk=loan_id).first()
            if loan is None:
                raise CirculationNotFoundError("loan does not exist")
            replay = find_replay_result(
                actor_id=actor_id,
                key=key,
                loan_id=loan_id,
                copy_status=copy_status,
            )
            if replay is not None:
                return replay
            if loan.status != Loan.Status.ACTIVE.value:
                raise CirculationConflictError(
                    "a new return key is not allowed for a non-ACTIVE loan"
                )
            closed_at = apply()
            save_return_result(
                actor_id=actor_id,
                key=key,
                loan_id=loan_id,
                copy_status=copy_status,
                closed_at=closed_at,
            )
            return ReturnResult(
                loan_id=loan_id,
                closed_at=closed_at,
                copy_status=copy_status,
                replayed=False,
            )
    except IntegrityError as exc:
        # A concurrent transaction may have saved the same (actor, key) on a
        # different loan; the failed transaction is fully rolled back. Re-read
        # the winner result to return replay or a controlled conflict.
        replay = find_replay_result(
            actor_id=actor_id,
            key=key,
            loan_id=loan_id,
            copy_status=copy_status,
        )
        if replay is not None:
            return replay
        raise ReturnIdempotencyConflictError(
            "idempotency key conflict during concurrent return"
        ) from exc
