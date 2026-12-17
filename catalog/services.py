from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import IntegrityError, transaction
from django.db.models import Model
from django.utils import timezone

from audit.contracts import AuditRecorder, format_audit_datetime
from audit.recorder import DjangoAuditRecorder
from catalog.contracts import (
    CatalogConflictError,
    CatalogNotFoundError,
    CatalogValidationError,
)
from catalog.fsm import (
    BOOK_COPY_STATUSES,
    LOAN_CLOSURE_STATUSES,
    InvalidBookCopyTransition,
    apply_copy_status_transition,
)
from catalog.models import Author, Book, BookCopy, Category
from catalog.permissions import ensure_catalog_manager

INVENTORY_UNIQUE_CONSTRAINT = "catalog_bookcopy_inventory_number_uniq"


def _pk(instance: Model) -> int:
    raw_pk: object = instance.pk
    if isinstance(raw_pk, int) and not isinstance(raw_pk, bool):
        return raw_pk
    raise RuntimeError("Saved catalog entity must have an integer primary key.")


def _normalize_required_text(value: object, *, field: str, label: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise CatalogValidationError({field: [f"{label} должно быть строкой."]})
    cleaned = value.strip()
    if not cleaned:
        raise CatalogValidationError({field: [f"{label} не может быть пустым."]})
    if len(cleaned) > max_length:
        raise CatalogValidationError(
            {field: [f"{label} не должно превышать {max_length} символов."]}
        )
    return cleaned


def _normalize_optional_text(value: object, *, field: str, label: str, max_length: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise CatalogValidationError({field: [f"{label} должно быть строкой."]})
    cleaned = value.strip()
    if len(cleaned) > max_length:
        raise CatalogValidationError(
            {field: [f"{label} не должно превышать {max_length} символов."]}
        )
    return cleaned


def _require_positive_int(value: object, *, field: str, message: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise CatalogValidationError({field: [message]})
    return value


def _normalize_author_ids(author_ids: Sequence[int] | None) -> list[int]:
    if author_ids is None:
        return []
    if isinstance(author_ids, (str, bytes)):
        raise CatalogValidationError({"authors": ["Некорректный список авторов."]})
    result: list[int] = []
    seen: set[int] = set()
    for raw_id in author_ids:
        author_id = _require_positive_int(
            raw_id,
            field="authors",
            message="Некорректный идентификатор автора.",
        )
        if author_id not in seen:
            seen.add(author_id)
            result.append(author_id)
    return sorted(result)


def _resolve_category(category_id: object, *, existing_category_id: int | None) -> Category:
    required_id = _require_positive_int(
        category_id,
        field="category",
        message="Категория обязательна.",
    )
    try:
        category = Category.objects.get(pk=required_id)
    except Category.DoesNotExist:
        raise CatalogValidationError({"category": ["Выбранная категория не найдена."]}) from None
    if category.archived_at is not None and int(category.pk) != existing_category_id:
        raise CatalogValidationError({"category": ["Нельзя выбрать архивную категорию."]})
    return category


def _resolve_authors(
    author_ids: Sequence[int] | None, *, existing_author_ids: frozenset[int]
) -> list[Author]:
    normalized_ids = _normalize_author_ids(author_ids)
    if not normalized_ids:
        return []
    found = {int(author.pk): author for author in Author.objects.filter(pk__in=normalized_ids)}
    if any(author_id not in found for author_id in normalized_ids):
        raise CatalogValidationError({"authors": ["Некоторые выбранные авторы не найдены."]})
    for author_id in normalized_ids:
        author = found[author_id]
        if author.archived_at is not None and author_id not in existing_author_ids:
            raise CatalogValidationError({"authors": ["Нельзя выбрать архивного автора."]})
    return [found[author_id] for author_id in normalized_ids]


def _resolve_book_for_copy(book_id: object) -> Book:
    required_id = _require_positive_int(
        book_id,
        field="book",
        message="Книга обязательна.",
    )
    try:
        book = Book.objects.get(pk=required_id)
    except Book.DoesNotExist:
        raise CatalogValidationError({"book": ["Выбранная книга не найдена."]}) from None
    if book.archived_at is not None:
        raise CatalogValidationError({"book": ["Нельзя выбрать архивную книгу."]})
    return book


def _format_optional_datetime(value: datetime | None) -> str | None:
    return format_audit_datetime(value) if value is not None else None


def _is_inventory_unique_violation(exc: IntegrityError) -> bool:
    cause = exc.__cause__
    diag = getattr(cause, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None)
    if isinstance(constraint_name, str):
        return constraint_name == INVENTORY_UNIQUE_CONSTRAINT
    return INVENTORY_UNIQUE_CONSTRAINT in str(exc)


class LocalCatalogService:
    """Concrete LocalCatalogOperations (FEAT-02).

    Mutations check the current server-side role, open their own atomic block
    (nested as a savepoint when the caller already has a transaction) and write
    exactly one AuditEvent through the injected AuditRecorder for a real state
    change. Archive/restore of an entity already in the target state is an
    idempotent no-op: permissions are still checked, but archived_at and other
    fields are unchanged and no AuditEvent is written. Book/BookCopy archive
    and BookCopy status primitives are local; FEAT-03 guarded services own
    active-loan checks, lock ordering and the outer transaction.
    """

    def __init__(self, recorder: AuditRecorder | None = None) -> None:
        self._recorder: AuditRecorder = recorder or DjangoAuditRecorder()

    def _record(
        self,
        *,
        actor: AbstractBaseUser,
        action: str,
        entity_type: str,
        entity_id: int,
        correlation_id: UUID,
        payload: dict[str, object],
    ) -> None:
        self._recorder.record(
            actor=actor,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            correlation_id=correlation_id,
            payload=payload,
        )

    def create_author(self, actor: AbstractBaseUser, *, name: str, correlation_id: UUID) -> Author:
        clean_name = _normalize_required_text(
            name,
            field="name",
            label="Имя автора",
            max_length=255,
        )
        with transaction.atomic():
            ensure_catalog_manager(actor)
            author = Author.objects.create(name=clean_name)
            self._record(
                actor=actor,
                action="author.created",
                entity_type="author",
                entity_id=_pk(author),
                correlation_id=correlation_id,
                payload={"changed_fields": ["name"]},
            )
            return author

    def update_author(
        self,
        actor: AbstractBaseUser,
        author_id: int,
        *,
        name: str,
        correlation_id: UUID,
    ) -> Author:
        clean_name = _normalize_required_text(
            name,
            field="name",
            label="Имя автора",
            max_length=255,
        )
        with transaction.atomic():
            ensure_catalog_manager(actor)
            try:
                author = Author.objects.select_for_update().get(pk=author_id)
            except Author.DoesNotExist:
                raise CatalogNotFoundError("Автор не найден.") from None
            changed_fields: list[str] = []
            if author.name != clean_name:
                author.name = clean_name
                changed_fields.append("name")
                author.save(update_fields=["name"])
            self._record(
                actor=actor,
                action="author.updated",
                entity_type="author",
                entity_id=_pk(author),
                correlation_id=correlation_id,
                payload={"changed_fields": changed_fields},
            )
            return author

    def archive_author(
        self, actor: AbstractBaseUser, author_id: int, *, correlation_id: UUID
    ) -> Author:
        return self._set_author_archived(
            actor,
            author_id,
            archived=True,
            correlation_id=correlation_id,
        )

    def restore_author(
        self, actor: AbstractBaseUser, author_id: int, *, correlation_id: UUID
    ) -> Author:
        return self._set_author_archived(
            actor,
            author_id,
            archived=False,
            correlation_id=correlation_id,
        )

    def _set_author_archived(
        self,
        actor: AbstractBaseUser,
        author_id: int,
        *,
        archived: bool,
        correlation_id: UUID,
    ) -> Author:
        with transaction.atomic():
            ensure_catalog_manager(actor)
            try:
                author = Author.objects.select_for_update().get(pk=author_id)
            except Author.DoesNotExist:
                raise CatalogNotFoundError("Автор не найден.") from None
            before = author.archived_at
            if archived:
                if before is not None:
                    return author
                after: datetime | None = timezone.now()
                action = "author.archived"
            else:
                if before is None:
                    return author
                after = None
                action = "author.restored"
            author.archived_at = after
            author.save(update_fields=["archived_at"])
            self._record(
                actor=actor,
                action=action,
                entity_type="author",
                entity_id=_pk(author),
                correlation_id=correlation_id,
                payload={
                    "archived_at_before": _format_optional_datetime(before),
                    "archived_at_after": _format_optional_datetime(after),
                },
            )
            return author

    def create_category(
        self, actor: AbstractBaseUser, *, name: str, correlation_id: UUID
    ) -> Category:
        clean_name = _normalize_required_text(
            name,
            field="name",
            label="Название категории",
            max_length=255,
        )
        with transaction.atomic():
            ensure_catalog_manager(actor)
            category = Category.objects.create(name=clean_name)
            self._record(
                actor=actor,
                action="category.created",
                entity_type="category",
                entity_id=_pk(category),
                correlation_id=correlation_id,
                payload={"changed_fields": ["name"]},
            )
            return category

    def update_category(
        self,
        actor: AbstractBaseUser,
        category_id: int,
        *,
        name: str,
        correlation_id: UUID,
    ) -> Category:
        clean_name = _normalize_required_text(
            name,
            field="name",
            label="Название категории",
            max_length=255,
        )
        with transaction.atomic():
            ensure_catalog_manager(actor)
            try:
                category = Category.objects.select_for_update().get(pk=category_id)
            except Category.DoesNotExist:
                raise CatalogNotFoundError("Категория не найдена.") from None
            changed_fields: list[str] = []
            if category.name != clean_name:
                category.name = clean_name
                changed_fields.append("name")
                category.save(update_fields=["name"])
            self._record(
                actor=actor,
                action="category.updated",
                entity_type="category",
                entity_id=_pk(category),
                correlation_id=correlation_id,
                payload={"changed_fields": changed_fields},
            )
            return category

    def archive_category(
        self, actor: AbstractBaseUser, category_id: int, *, correlation_id: UUID
    ) -> Category:
        return self._set_category_archived(
            actor,
            category_id,
            archived=True,
            correlation_id=correlation_id,
        )

    def restore_category(
        self, actor: AbstractBaseUser, category_id: int, *, correlation_id: UUID
    ) -> Category:
        return self._set_category_archived(
            actor,
            category_id,
            archived=False,
            correlation_id=correlation_id,
        )

    def _set_category_archived(
        self,
        actor: AbstractBaseUser,
        category_id: int,
        *,
        archived: bool,
        correlation_id: UUID,
    ) -> Category:
        with transaction.atomic():
            ensure_catalog_manager(actor)
            try:
                category = Category.objects.select_for_update().get(pk=category_id)
            except Category.DoesNotExist:
                raise CatalogNotFoundError("Категория не найдена.") from None
            before = category.archived_at
            if archived:
                if before is not None:
                    return category
                after: datetime | None = timezone.now()
                action = "category.archived"
            else:
                if before is None:
                    return category
                after = None
                action = "category.restored"
            category.archived_at = after
            category.save(update_fields=["archived_at"])
            self._record(
                actor=actor,
                action=action,
                entity_type="category",
                entity_id=_pk(category),
                correlation_id=correlation_id,
                payload={
                    "archived_at_before": _format_optional_datetime(before),
                    "archived_at_after": _format_optional_datetime(after),
                },
            )
            return category

    def create_book(
        self,
        actor: AbstractBaseUser,
        *,
        title: str,
        category_id: int,
        author_ids: Sequence[int] = (),
        isbn: str = "",
        correlation_id: UUID,
    ) -> Book:
        clean_title = _normalize_required_text(
            title,
            field="title",
            label="Название книги",
            max_length=500,
        )
        clean_isbn = _normalize_optional_text(
            isbn,
            field="isbn",
            label="ISBN",
            max_length=32,
        )
        with transaction.atomic():
            ensure_catalog_manager(actor)
            category = _resolve_category(category_id, existing_category_id=None)
            authors = _resolve_authors(author_ids, existing_author_ids=frozenset())
            book = Book.objects.create(
                title=clean_title,
                category=category,
                isbn=clean_isbn,
            )
            book.authors.set(authors)
            self._record(
                actor=actor,
                action="book.created",
                entity_type="book",
                entity_id=_pk(book),
                correlation_id=correlation_id,
                payload={"changed_fields": ["title", "category", "isbn", "authors"]},
            )
            return book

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
    ) -> Book:
        clean_title = _normalize_required_text(
            title,
            field="title",
            label="Название книги",
            max_length=500,
        )
        clean_isbn = _normalize_optional_text(
            isbn,
            field="isbn",
            label="ISBN",
            max_length=32,
        )
        with transaction.atomic():
            ensure_catalog_manager(actor)
            try:
                book = Book.objects.select_for_update().get(pk=book_id)
            except Book.DoesNotExist:
                raise CatalogNotFoundError("Книга не найдена.") from None
            if book.archived_at is not None:
                raise CatalogConflictError("Архивную книгу нельзя редактировать.")
            existing_category_id = int(book.category_id)
            existing_author_ids = frozenset(
                int(author_id) for author_id in book.authors.values_list("id", flat=True)
            )
            category = _resolve_category(
                category_id,
                existing_category_id=existing_category_id,
            )
            authors = _resolve_authors(
                author_ids,
                existing_author_ids=existing_author_ids,
            )
            changed_fields: list[str] = []
            update_fields: list[str] = []
            if book.title != clean_title:
                book.title = clean_title
                changed_fields.append("title")
                update_fields.append("title")
            if existing_category_id != int(category.pk):
                book.category = category
                changed_fields.append("category")
                update_fields.append("category")
            if book.isbn != clean_isbn:
                book.isbn = clean_isbn
                changed_fields.append("isbn")
                update_fields.append("isbn")
            new_author_ids = frozenset(int(author.pk) for author in authors)
            if existing_author_ids != new_author_ids:
                changed_fields.append("authors")
                book.authors.set(authors)
            if update_fields:
                book.save(update_fields=update_fields)
            self._record(
                actor=actor,
                action="book.updated",
                entity_type="book",
                entity_id=_pk(book),
                correlation_id=correlation_id,
                payload={"changed_fields": changed_fields},
            )
            return book

    def create_book_copy(
        self,
        actor: AbstractBaseUser,
        *,
        book_id: int,
        inventory_number: str,
        correlation_id: UUID,
    ) -> BookCopy:
        clean_number = _normalize_required_text(
            inventory_number,
            field="inventory_number",
            label="Инвентарный номер",
            max_length=100,
        )
        try:
            with transaction.atomic():
                ensure_catalog_manager(actor)
                book = _resolve_book_for_copy(book_id)
                copy = BookCopy.objects.create(
                    book=book,
                    inventory_number=clean_number,
                    status=BookCopy.Status.OK,
                )
                self._record(
                    actor=actor,
                    action="book_copy.created",
                    entity_type="book_copy",
                    entity_id=_pk(copy),
                    correlation_id=correlation_id,
                    payload={"changed_fields": ["book", "inventory_number", "status"]},
                )
                return copy
        except IntegrityError as exc:
            if _is_inventory_unique_violation(exc):
                raise CatalogConflictError("Такой инвентарный номер уже используется.") from exc
            raise

    def update_book_copy_metadata(
        self,
        actor: AbstractBaseUser,
        copy_id: int,
        *,
        book_id: int,
        inventory_number: str,
        correlation_id: UUID,
    ) -> BookCopy:
        clean_number = _normalize_required_text(
            inventory_number,
            field="inventory_number",
            label="Инвентарный номер",
            max_length=100,
        )
        try:
            with transaction.atomic():
                ensure_catalog_manager(actor)
                try:
                    copy = BookCopy.objects.select_for_update().get(pk=copy_id)
                except BookCopy.DoesNotExist:
                    raise CatalogNotFoundError("Экземпляр не найден.") from None
                if copy.archived_at is not None:
                    raise CatalogConflictError("Архивный экземпляр нельзя редактировать.")
                book = _resolve_book_for_copy(book_id)
                changed_fields: list[str] = []
                update_fields: list[str] = []
                if int(copy.book_id) != int(book.pk):
                    copy.book = book
                    changed_fields.append("book")
                    update_fields.append("book")
                if copy.inventory_number != clean_number:
                    copy.inventory_number = clean_number
                    changed_fields.append("inventory_number")
                    update_fields.append("inventory_number")
                if update_fields:
                    copy.save(update_fields=update_fields)
                self._record(
                    actor=actor,
                    action="book_copy.updated",
                    entity_type="book_copy",
                    entity_id=_pk(copy),
                    correlation_id=correlation_id,
                    payload={"changed_fields": changed_fields},
                )
                return copy
        except IntegrityError as exc:
            if _is_inventory_unique_violation(exc):
                raise CatalogConflictError("Такой инвентарный номер уже используется.") from exc
            raise

    def apply_copy_status_transition_local(
        self,
        actor: AbstractBaseUser,
        copy_id: int,
        *,
        target_status: str,
        correlation_id: UUID,
    ) -> BookCopy:
        """Manual FSM transition for a copy with no ACTIVE loan (FEAT-03 guard)."""

        if target_status not in BOOK_COPY_STATUSES:
            raise CatalogValidationError({"status": ["Некорректный статус экземпляра."]})
        with transaction.atomic():
            ensure_catalog_manager(actor)
            try:
                copy = BookCopy.objects.select_for_update().select_related("book").get(pk=copy_id)
            except BookCopy.DoesNotExist:
                raise CatalogNotFoundError("Экземпляр не найден.") from None
            if copy.archived_at is not None or copy.book.archived_at is not None:
                raise CatalogConflictError("Архивный экземпляр недоступен для операций.")
            status_before = copy.status
            try:
                apply_copy_status_transition(copy, target_status)
            except InvalidBookCopyTransition as exc:
                raise CatalogConflictError(str(exc)) from exc
            copy.save(update_fields=["status"])
            self._record(
                actor=actor,
                action="book_copy.status_changed",
                entity_type="book_copy",
                entity_id=_pk(copy),
                correlation_id=correlation_id,
                payload={
                    "status_before": status_before,
                    "status_after": copy.status,
                },
            )
            return copy

    def apply_loan_copy_status_local(
        self,
        actor: AbstractBaseUser,
        copy_id: int,
        *,
        target_status: str,
        correlation_id: UUID,
    ) -> BookCopy:
        """Apply copy status as part of a FEAT-03 return/loss transaction.

        Additive helper proposed for contracts.LocalCatalogOperations: it runs
        the same FSM and updates BookCopy, but writes no AuditEvent because the
        guarded circulation service records exactly one loan.returned or
        loan.lost event carrying copy_status_before/copy_status_after. The
        caller supplies the active-loan guard, locks and outer transaction.
        """

        del correlation_id  # audit is written by the guarded circulation service
        if target_status not in LOAN_CLOSURE_STATUSES:
            raise CatalogValidationError({"status": ["Некорректный статус возврата/потери."]})
        with transaction.atomic():
            ensure_catalog_manager(actor)
            try:
                copy = BookCopy.objects.select_for_update().get(pk=copy_id)
            except BookCopy.DoesNotExist:
                raise CatalogNotFoundError("Экземпляр не найден.") from None
            if target_status == copy.status:
                return copy
            try:
                apply_copy_status_transition(copy, target_status)
            except InvalidBookCopyTransition as exc:
                raise CatalogConflictError(str(exc)) from exc
            copy.save(update_fields=["status"])
            return copy

    def set_book_archived_local(
        self,
        actor: AbstractBaseUser,
        book_id: int,
        *,
        archived: bool,
        correlation_id: UUID,
    ) -> Book:
        """Set Book.archived_at; repeated archive/restore is an idempotent no-op.

        FEAT-03 guarded service checks ACTIVE loans before calling this method.
        """

        with transaction.atomic():
            ensure_catalog_manager(actor)
            try:
                book = Book.objects.select_for_update().get(pk=book_id)
            except Book.DoesNotExist:
                raise CatalogNotFoundError("Книга не найдена.") from None
            before = book.archived_at
            if archived:
                if before is not None:
                    return book
                after: datetime | None = timezone.now()
                action = "book.archived"
            else:
                if before is None:
                    return book
                after = None
                action = "book.restored"
            book.archived_at = after
            book.save(update_fields=["archived_at"])
            self._record(
                actor=actor,
                action=action,
                entity_type="book",
                entity_id=_pk(book),
                correlation_id=correlation_id,
                payload={
                    "archived_at_before": _format_optional_datetime(before),
                    "archived_at_after": _format_optional_datetime(after),
                },
            )
            return book

    def set_book_copy_archived_local(
        self,
        actor: AbstractBaseUser,
        copy_id: int,
        *,
        archived: bool,
        correlation_id: UUID,
    ) -> BookCopy:
        """Set BookCopy.archived_at; repeated archive/restore is an idempotent no-op.

        FEAT-03 guarded service checks ACTIVE loans before calling this method.
        """

        with transaction.atomic():
            ensure_catalog_manager(actor)
            try:
                copy = BookCopy.objects.select_for_update().get(pk=copy_id)
            except BookCopy.DoesNotExist:
                raise CatalogNotFoundError("Экземпляр не найден.") from None
            before = copy.archived_at
            if archived:
                if before is not None:
                    return copy
                after: datetime | None = timezone.now()
                action = "book_copy.archived"
            else:
                if before is None:
                    return copy
                after = None
                action = "book_copy.restored"
            copy.archived_at = after
            copy.save(update_fields=["archived_at"])
            self._record(
                actor=actor,
                action=action,
                entity_type="book_copy",
                entity_id=_pk(copy),
                correlation_id=correlation_id,
                payload={
                    "archived_at_before": _format_optional_datetime(before),
                    "archived_at_after": _format_optional_datetime(after),
                },
            )
            return copy
