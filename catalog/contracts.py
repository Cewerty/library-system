from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from django.contrib.auth.base_user import AbstractBaseUser

from catalog.models import Author, Book, BookCopy, Category


class CatalogError(Exception):
    """Base error for catalog public operations."""


class CatalogNotFoundError(CatalogError):
    """Requested catalog entity does not exist."""


class CatalogValidationError(CatalogError):
    """Validated input is invalid; field errors are available to callers."""


class CatalogConflictError(CatalogError):
    """Unique/state conflict converted from PostgreSQL after rollback/savepoint."""


class LocalCatalogOperations(Protocol):
    """Synchronous local catalog capabilities (FEAT-02 implementation).

    All real mutations are audited through AuditRecorder in the caller's
    transaction (or an atomic block opened by the operation). Archive/restore
    of an entity already in the target state is an idempotent no-op: the
    operation succeeds after the permission check, preserves archived_at and
    all other fields, and writes no AuditEvent. Author/Category archiving is
    local. Book/BookCopy archive and BookCopy status transition primitives are
    called by circulation guarded services inside an outer transaction; they
    must not be exposed directly to views/Admin for Book/BookCopy when the
    active-loan guard is required.
    """

    def create_author(
        self, actor: AbstractBaseUser, *, name: str, correlation_id: UUID
    ) -> Author: ...

    def update_author(
        self,
        actor: AbstractBaseUser,
        author_id: int,
        *,
        name: str,
        correlation_id: UUID,
    ) -> Author: ...

    def archive_author(
        self, actor: AbstractBaseUser, author_id: int, *, correlation_id: UUID
    ) -> Author:
        """Archive an author; already archived is an idempotent no-op."""
        ...

    def restore_author(
        self, actor: AbstractBaseUser, author_id: int, *, correlation_id: UUID
    ) -> Author:
        """Restore an author; already active is an idempotent no-op."""
        ...

    def create_category(
        self, actor: AbstractBaseUser, *, name: str, correlation_id: UUID
    ) -> Category: ...

    def update_category(
        self,
        actor: AbstractBaseUser,
        category_id: int,
        *,
        name: str,
        correlation_id: UUID,
    ) -> Category: ...

    def archive_category(
        self, actor: AbstractBaseUser, category_id: int, *, correlation_id: UUID
    ) -> Category:
        """Archive a category; already archived is an idempotent no-op."""
        ...

    def restore_category(
        self, actor: AbstractBaseUser, category_id: int, *, correlation_id: UUID
    ) -> Category:
        """Restore a category; already active is an idempotent no-op."""
        ...

    def create_book(
        self,
        actor: AbstractBaseUser,
        *,
        title: str,
        category_id: int,
        author_ids: Sequence[int] = (),
        isbn: str = "",
        correlation_id: UUID,
    ) -> Book: ...

    def update_book(
        self,
        actor: AbstractBaseUser,
        book_id: int,
        *,
        title: str,
        category_id: int,
        author_ids: Sequence[int] = (),
        isbn: str = "",
        correlation_id: UUID,
    ) -> Book: ...

    def create_book_copy(
        self,
        actor: AbstractBaseUser,
        *,
        book_id: int,
        inventory_number: str,
        correlation_id: UUID,
    ) -> BookCopy: ...

    def update_book_copy_metadata(
        self,
        actor: AbstractBaseUser,
        copy_id: int,
        *,
        book_id: int,
        inventory_number: str,
        correlation_id: UUID,
    ) -> BookCopy: ...

    def apply_copy_status_transition_local(
        self,
        actor: AbstractBaseUser,
        copy_id: int,
        *,
        target_status: str,
        correlation_id: UUID,
    ) -> BookCopy:
        """Validate BookCopy FSM transition, update status and audit it.

        Precondition: the caller has checked that there is no ACTIVE loan and
        holds the Book -> BookCopy locks. Not for direct view/Admin use.
        """
        ...

    def apply_locked_loan_transition(self, copy: BookCopy, target_status: str) -> None:
        """Persist an FSM transition for return, loss or reversal.

        Circulation owns authorization, transaction, locks and the loan event.
        The caller passes the locked copy while no ACTIVE loan exists.
        """
        ...

    def apply_loan_copy_status_local(
        self,
        actor: AbstractBaseUser,
        copy_id: int,
        *,
        target_status: str,
        correlation_id: UUID,
    ) -> BookCopy:
        """Apply copy status inside a guarded circulation transaction.

        Validates the BookCopy FSM and updates the status without writing
        AuditEvent: the guarded circulation service records the single
        loan.returned/loan.lost event with copy_status_before/after. The
        caller supplies the active-loan guard, locks in ADR-0007 order and
        the outer transaction.
        """
        ...

    def set_book_archived_local(
        self,
        actor: AbstractBaseUser,
        book_id: int,
        *,
        archived: bool,
        correlation_id: UUID,
    ) -> Book:
        """Set Book archived state; already in target state is a no-op.

        Caller supplies the ACTIVE-loan guard (and outer transaction/locks for
        Book/BookCopy) before invoking this primitive.
        """
        ...

    def set_book_copy_archived_local(
        self,
        actor: AbstractBaseUser,
        copy_id: int,
        *,
        archived: bool,
        correlation_id: UUID,
    ) -> BookCopy:
        """Set BookCopy archived state; already in target state is a no-op.

        Caller supplies the ACTIVE-loan guard (and outer transaction/locks for
        Book/BookCopy) before invoking this primitive.
        """
        ...
