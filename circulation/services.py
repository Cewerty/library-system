from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import date, datetime
from uuid import UUID

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import User
from audit.contracts import AuditRecorder, format_audit_date, format_audit_datetime
from audit.recorder import DjangoAuditRecorder
from catalog.contracts import (
    CatalogConflictError,
    CatalogNotFoundError,
    CatalogValidationError,
    LocalCatalogOperations,
)
from catalog.models import Book, BookCopy
from catalog.services import LocalCatalogService
from circulation.constants import CLUB_TZ
from circulation.contracts import (
    CirculationConflictError,
    CirculationNotFoundError,
    CirculationValidationError,
    InactiveReaderError,
    OverdueLoanBlockError,
    ReturnResult,
)
from circulation.idempotency import execute_idempotent_return
from circulation.models import Loan
from circulation.permissions import require_operator


@contextmanager
def _operation(actor: AbstractBaseUser) -> Generator[None]:
    try:
        with transaction.atomic():
            require_operator(actor)
            yield
    except (ObjectDoesNotExist, CatalogNotFoundError) as exc:
        raise CirculationNotFoundError("unknown loan, reader, book or copy") from exc
    except CatalogValidationError as exc:
        raise CirculationValidationError("invalid catalog operation") from exc
    except (IntegrityError, CatalogConflictError) as exc:
        raise CirculationConflictError("operation conflicts with current state") from exc


def _lock_copy(copy_id: int) -> tuple[Book, BookCopy]:
    book_id = BookCopy.objects.only("book_id").get(pk=copy_id).book_id
    book = Book.objects.select_for_update().get(pk=book_id)
    copy = BookCopy.objects.select_for_update().get(pk=copy_id)
    if copy.book_id != book.pk:
        raise CirculationConflictError("copy moved to another book")
    return book, copy


def _lock_parents(loan_id: int) -> tuple[Book, BookCopy]:
    ref = Loan.objects.only("reader_id", "copy_id").get(pk=loan_id)
    User.objects.select_for_update().only("pk").get(pk=ref.reader_id)
    return _lock_copy(ref.copy_id)


def _require_free(copy: BookCopy) -> None:
    if Loan.objects.select_for_update().filter(copy=copy, status=Loan.Status.ACTIVE.value).exists():
        raise CirculationConflictError("copy is on loan")


def _reason(reason: str) -> str:
    if not reason.strip():
        raise CirculationValidationError("reason is required")
    return reason.strip()


def _close(loan: Loan, status: str) -> datetime:
    if loan.status != Loan.Status.ACTIVE.value:
        raise CirculationConflictError("loan is not active")
    now = timezone.now()
    if now < loan.issued_at:
        raise CirculationConflictError("closure precedes issue")
    loan.closed_at = now
    loan.status = status
    loan.save(update_fields=["status", "closed_at", "cancellation_reason"])
    return now


class CirculationService:
    def __init__(
        self,
        catalog: LocalCatalogOperations | None = None,
        *,
        recorder: AuditRecorder | None = None,
    ) -> None:
        self._catalog: LocalCatalogOperations = (
            catalog if catalog is not None else LocalCatalogService()
        )
        self._recorder = recorder if recorder is not None else DjangoAuditRecorder()

    @property
    def catalog(self) -> LocalCatalogOperations:
        return self._catalog

    def _record(
        self,
        actor: AbstractBaseUser,
        loan: Loan,
        action: str,
        correlation_id: UUID,
        **details: object,
    ) -> None:
        self._recorder.record(
            actor=actor,
            action=action,
            entity_type="loan",
            entity_id=loan.pk,
            correlation_id=correlation_id,
            payload={"reader_id": loan.reader_id, "copy_id": loan.copy_id, **details},
        )

    def issue_loan(
        self,
        actor: AbstractBaseUser,
        *,
        reader_id: int,
        copy_id: int,
        due_date: date,
        correlation_id: UUID,
    ) -> Loan:
        with _operation(actor):
            reader = User.objects.select_for_update().get(pk=reader_id)
            book, copy = _lock_copy(copy_id)
            require_operator(actor)
            if not reader.is_active:
                raise InactiveReaderError("reader is inactive")
            if book.archived_at or copy.archived_at or copy.status != BookCopy.Status.OK.value:
                raise CirculationConflictError("copy is unavailable")
            _require_free(copy)
            now = timezone.now()
            today = now.astimezone(CLUB_TZ).date()
            if type(due_date) is not date or due_date < today:
                raise CirculationValidationError("invalid due date")
            if Loan.objects.filter(
                reader=reader, status=Loan.Status.ACTIVE.value, due_date__lt=today
            ).exists():
                raise OverdueLoanBlockError("reader has overdue loans")
            loan = Loan.objects.create(
                reader=reader,
                copy=copy,
                issued_at=now,
                due_date=due_date,
                status=Loan.Status.ACTIVE.value,
            )
            self._record(
                actor,
                loan,
                "loan.issued",
                correlation_id,
                issued_at=format_audit_datetime(now),
                due_date=format_audit_date(due_date),
            )
            return loan

    def _finish(
        self, actor: AbstractBaseUser, loan: Loan, copy: BookCopy, target: str, correlation_id: UUID
    ) -> datetime:
        before = copy.status
        lost = target == BookCopy.Status.LOST.value
        closed = _close(loan, Loan.Status.LOST.value if lost else Loan.Status.RETURNED.value)
        if before != target:
            # FEAT-02 runs its FSM on the locked row. The loan event owns both statuses.
            updated = self.catalog.apply_loan_copy_status_local(
                actor,
                copy.pk,
                target_status=target,
                correlation_id=correlation_id,
            )
            copy.refresh_from_db(fields=["status"])
            if updated.status != target or copy.status != target:
                raise CirculationConflictError("copy transition was not persisted")
        self._record(
            actor,
            loan,
            "loan.lost" if lost else "loan.returned",
            correlation_id,
            closed_at=format_audit_datetime(closed),
            copy_status_before=before,
            copy_status_after=target,
        )
        return closed

    def return_loan(
        self,
        actor: AbstractBaseUser,
        *,
        loan_id: int,
        copy_status: str,
        idempotency_key: UUID,
        correlation_id: UUID,
    ) -> ReturnResult:
        with _operation(actor):
            if type(loan_id) is not int or type(idempotency_key) is not UUID:
                raise CirculationValidationError("expected loan ID and UUID")
            _, copy = _lock_parents(loan_id)
            require_operator(actor)

            def apply() -> datetime:
                loan = Loan.objects.get(pk=loan_id, copy=copy)
                return self._finish(actor, loan, copy, copy_status, correlation_id)

            return execute_idempotent_return(
                actor_id=actor.pk,
                key=idempotency_key,
                loan_id=loan_id,
                copy_status=copy_status,
                apply=apply,
            )

    def mark_loan_lost(
        self, actor: AbstractBaseUser, *, loan_id: int, correlation_id: UUID
    ) -> Loan:
        with _operation(actor):
            _, copy = _lock_parents(loan_id)
            loan = Loan.objects.select_for_update().get(pk=loan_id, copy=copy)
            require_operator(actor)
            self._finish(actor, loan, copy, BookCopy.Status.LOST.value, correlation_id)
            return loan

    def cancel_loan(
        self, actor: AbstractBaseUser, *, loan_id: int, reason: str, correlation_id: UUID
    ) -> Loan:
        with _operation(actor):
            _, copy = _lock_parents(loan_id)
            loan = Loan.objects.select_for_update().get(pk=loan_id, copy=copy)
            require_operator(actor)
            if copy.status != BookCopy.Status.OK.value:
                raise CirculationConflictError("cancellation requires an OK copy")
            loan.cancellation_reason = _reason(reason)
            closed = _close(loan, Loan.Status.CANCELLED.value)
            self._record(
                actor,
                loan,
                "loan.cancelled",
                correlation_id,
                closed_at=format_audit_datetime(closed),
                reason=loan.cancellation_reason,
            )
            return loan

    def reverse_return(
        self, actor: AbstractBaseUser, *, loan_id: int, reason: str, correlation_id: UUID
    ) -> Loan:
        with _operation(actor):
            book, copy = _lock_parents(loan_id)
            loan = Loan.objects.select_for_update().get(pk=loan_id, copy=copy)
            require_operator(actor)
            reason = _reason(reason)
            if (
                loan.status != Loan.Status.RETURNED.value
                or loan.closed_at is None
                or book.archived_at
                or copy.archived_at
                or copy.status not in (BookCopy.Status.OK.value, BookCopy.Status.DAMAGED.value)
                or Loan.objects.filter(copy=copy, pk__gt=loan.pk).exists()
            ):
                raise CirculationConflictError("return cannot be reversed")
            before = loan.closed_at
            if copy.status != BookCopy.Status.OK.value:
                updated = self.catalog.apply_loan_copy_status_local(
                    actor,
                    copy.pk,
                    target_status=BookCopy.Status.OK.value,
                    correlation_id=correlation_id,
                )
                copy.refresh_from_db(fields=["status"])
                if (
                    updated.status != BookCopy.Status.OK.value
                    or copy.status != BookCopy.Status.OK.value
                ):
                    raise CirculationConflictError("copy was not restored to OK")
            loan.status = Loan.Status.ACTIVE.value
            loan.closed_at = None
            loan.save(update_fields=["status", "closed_at"])
            self._record(
                actor,
                loan,
                "loan.return_reversal",
                correlation_id,
                closed_at_before=format_audit_datetime(before),
                reason=reason,
            )
            return loan

    def _book_archive(
        self, actor: AbstractBaseUser, book_id: int, archived: bool, correlation_id: UUID
    ) -> None:
        with _operation(actor):
            book = Book.objects.select_for_update().get(pk=book_id)
            require_operator(actor)
            if (
                archived
                and Loan.objects.filter(copy__book=book, status=Loan.Status.ACTIVE.value).exists()
            ):
                raise CirculationConflictError("book has active loans")
            self.catalog.set_book_archived_local(
                actor, book_id, archived=archived, correlation_id=correlation_id
            )

    def archive_book(self, actor: AbstractBaseUser, book_id: int, *, correlation_id: UUID) -> None:
        self._book_archive(actor, book_id, True, correlation_id)

    def restore_book(self, actor: AbstractBaseUser, book_id: int, *, correlation_id: UUID) -> None:
        self._book_archive(actor, book_id, False, correlation_id)

    def _copy_archive(
        self, actor: AbstractBaseUser, copy_id: int, archived: bool, correlation_id: UUID
    ) -> None:
        with _operation(actor):
            book, copy = _lock_copy(copy_id)
            require_operator(actor)
            if book.archived_at:
                raise CirculationConflictError("book is archived")
            _require_free(copy)
            self.catalog.set_book_copy_archived_local(
                actor, copy_id, archived=archived, correlation_id=correlation_id
            )

    def archive_book_copy(
        self, actor: AbstractBaseUser, copy_id: int, *, correlation_id: UUID
    ) -> None:
        self._copy_archive(actor, copy_id, True, correlation_id)

    def restore_book_copy(
        self, actor: AbstractBaseUser, copy_id: int, *, correlation_id: UUID
    ) -> None:
        self._copy_archive(actor, copy_id, False, correlation_id)

    def transition_book_copy(
        self, actor: AbstractBaseUser, copy_id: int, *, target_status: str, correlation_id: UUID
    ) -> None:
        with _operation(actor):
            book, copy = _lock_copy(copy_id)
            require_operator(actor)
            if book.archived_at or copy.archived_at:
                raise CirculationConflictError("book or copy is archived")
            _require_free(copy)
            self.catalog.apply_copy_status_transition_local(
                actor, copy_id, target_status=target_status, correlation_id=correlation_id
            )
