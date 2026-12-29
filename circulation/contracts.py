from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from django.contrib.auth.base_user import AbstractBaseUser

from circulation.models import Loan


class CirculationError(Exception):
    """Base error for circulation public operations."""


class CirculationNotFoundError(CirculationError):
    """Requested loan/book/copy/reader does not exist."""


class CirculationValidationError(CirculationError):
    """Input or transition is invalid; callers show a controlled error."""


class CirculationConflictError(CirculationError):
    """State/race conflict; callers translate into a controlled failure."""


class ReturnIdempotencyConflictError(CirculationConflictError):
    """Same (actor, key) used with different loan_id or copy_status."""


class OverdueLoanBlockError(CirculationConflictError):
    """Reader has an ACTIVE overdue loan (INV-10)."""


class InactiveReaderError(CirculationConflictError):
    """Deactivated reader cannot receive a new loan (INV-16)."""


@dataclass(frozen=True, slots=True)
class ReturnResult:
    loan_id: int
    closed_at: datetime
    copy_status: str
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class OwnLoanView:
    loan_id: int
    book_id: int
    book_title: str
    issued_at: datetime
    due_date: date
    status: str
    closed_at: datetime | None
    is_overdue: bool


class GuardedCirculationOperations(Protocol):
    """Synchronous guarded operations owned by circulation (FEAT-03 impl).

    Common rules: permission checks are server-side inside the operation;
    the effect and AuditEvent are committed in one transaction; locks are
    taken in order User reader -> Book -> BookCopy -> existing Loan; catalog
    local capabilities are called inside the same transaction; errors are
    controlled exceptions from this module.
    """

    def issue_loan(
        self,
        actor: AbstractBaseUser,
        *,
        reader_id: int,
        copy_id: int,
        due_date: date,
        correlation_id: UUID,
    ) -> Loan: ...

    def return_loan(
        self,
        actor: AbstractBaseUser,
        *,
        loan_id: int,
        copy_status: str,
        idempotency_key: UUID,
        correlation_id: UUID,
    ) -> ReturnResult:
        """Return an ACTIVE loan idempotently by (actor_id, key).

        - first success atomically saves Loan RETURNED/closed_at, BookCopy
          status (OK or DAMAGED), AuditEvent loan.returned and
          ReturnIdempotencyRecord with original closed_at/copy_status;
        - same actor+key with same typed loan_id/copy_status returns the saved
          result (replayed=True) without mutation or AuditEvent, including
          after a later return reversal;
        - same actor+key with another loan_id/copy_status raises
          ReturnIdempotencyConflictError;
        - a new key for an already RETURNED/closed loan is rejected by the
          service; rollback removes the key record with the effect/audit;
        - lock order (ADR-0007): the FEAT-03 service wraps the operation in
          one ``transaction.atomic()`` and locks User читателя -> Book ->
          BookCopy BEFORE calling the idempotency helper; the helper then
          locks the existing Loan last. ``apply`` must not take those locks.
        """
        ...

    def mark_loan_lost(
        self,
        actor: AbstractBaseUser,
        *,
        loan_id: int,
        correlation_id: UUID,
    ) -> Loan: ...

    def cancel_loan(
        self,
        actor: AbstractBaseUser,
        *,
        loan_id: int,
        reason: str,
        correlation_id: UUID,
    ) -> Loan: ...

    def reverse_return(
        self,
        actor: AbstractBaseUser,
        *,
        loan_id: int,
        reason: str,
        correlation_id: UUID,
    ) -> Loan:
        """Compensate erroneous RETURNED -> ACTIVE with non-empty reason.

        DAMAGED copy status from the original return is allowed; any later
        Loan for this same copy (not other current loans of the reader),
        archived copy/book or copy status LOST/WRITTEN_OFF reject the
        reversal. AuditEvent loan.return_reversal stores closed_at_before and
        reason; the original return audit stays unchanged.
        """
        ...

    def archive_book(self, actor: AbstractBaseUser, book_id: int, *, correlation_id: UUID) -> None:
        """Archive a book; already archived is a no-op unless ACTIVE loans exist."""
        ...

    def restore_book(self, actor: AbstractBaseUser, book_id: int, *, correlation_id: UUID) -> None:
        """Restore a book; already active is an idempotent no-op."""
        ...

    def archive_book_copy(
        self, actor: AbstractBaseUser, copy_id: int, *, correlation_id: UUID
    ) -> None:
        """Archive a copy; already archived is a no-op unless an ACTIVE loan exists."""
        ...

    def restore_book_copy(
        self, actor: AbstractBaseUser, copy_id: int, *, correlation_id: UUID
    ) -> None:
        """Restore a copy; already active is an idempotent no-op."""
        ...

    def transition_book_copy(
        self,
        actor: AbstractBaseUser,
        copy_id: int,
        *,
        target_status: str,
        correlation_id: UUID,
    ) -> None: ...


class AvailabilityQuery(Protocol):
    """Public read query provided by circulation for catalog/web composition."""

    def available_counts(self, book_ids: Sequence[int]) -> Mapping[int, int]: ...


class OwnLoansQuery(Protocol):
    """Public read query for a reader's own loans (cabinet via web)."""

    def own_loans(self, reader_id: int) -> Sequence[OwnLoanView]: ...
