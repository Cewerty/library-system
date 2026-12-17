# ruff: noqa: RUF001
from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from django.contrib.auth.base_user import AbstractBaseUser

from accounts.models import UserRole
from audit.contracts import AuditContractError, format_audit_datetime
from audit.models import AuditEvent
from audit.recorder import DjangoAuditRecorder
from catalog.contracts import (
    CatalogConflictError,
    CatalogError,
    CatalogNotFoundError,
    CatalogValidationError,
)
from catalog.models import Author, Book, BookCopy, Category
from catalog.permissions import CatalogPermissionError
from catalog.services import LocalCatalogService
from tests.factories import (
    make_author,
    make_book,
    make_book_copy,
    make_category,
    make_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def _librarian() -> AbstractBaseUser:
    return make_user(role="librarian")


def _events(*, correlation_id: UUID) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(correlation_id=correlation_id).order_by("id"))


def _assert_validation_error(exc: BaseException, field: str) -> None:
    assert isinstance(exc, CatalogValidationError)
    assert field in str(exc)


def test_permissions_are_checked_from_current_database_state() -> None:
    service = LocalCatalogService()
    reader = make_user(role="reader")
    inactive_librarian = make_user(role="librarian", is_active=False)
    no_role = make_user(role=None)
    librarian = make_user(role="librarian")
    admin = make_user(role="admin")

    for actor in (reader, inactive_librarian, no_role):
        correlation_id = uuid4()
        with pytest.raises(CatalogPermissionError):
            service.create_author(actor, name="Запрещённый автор", correlation_id=correlation_id)
        assert not Author.objects.filter(name="Запрещённый автор").exists()
        assert not AuditEvent.objects.filter(correlation_id=correlation_id).exists()

    created = service.create_author(
        librarian,
        name="  Разрешённый автор  ",
        correlation_id=uuid4(),
    )
    assert created.name == "Разрешённый автор"

    created_by_admin = service.create_author(
        admin,
        name="Автор администратора",
        correlation_id=uuid4(),
    )
    assert created_by_admin.pk != created.pk

    # Role downgrade/deactivation takes effect on the very next operation even
    # when the caller keeps the same User instance.
    UserRole.objects.filter(user=librarian).update(role="reader")
    with pytest.raises(CatalogPermissionError):
        service.create_author(librarian, name="После понижения", correlation_id=uuid4())
    admin.is_active = False
    admin.save(update_fields=["is_active"])
    with pytest.raises(CatalogPermissionError):
        service.create_author(admin, name="После деактивации", correlation_id=uuid4())
    assert not Author.objects.filter(name__in=["После понижения", "После деактивации"]).exists()


def test_author_and_category_crud_archive_restore_and_audit() -> None:
    service = LocalCatalogService(recorder=DjangoAuditRecorder())
    actor = _librarian()

    correlation_id = uuid4()
    author = service.create_author(actor, name="  Иван Петров  ", correlation_id=correlation_id)
    assert author.name == "Иван Петров"
    created_events = _events(correlation_id=correlation_id)
    assert len(created_events) == 1
    assert created_events[0].action == "author.created"
    assert created_events[0].entity_type == "author"
    assert created_events[0].entity_id == author.pk
    assert created_events[0].actor_id == actor.pk
    assert created_events[0].payload == {"changed_fields": ["name"]}

    for invalid_name in ("", "   ", "a" * 256):
        correlation_id = uuid4()
        with pytest.raises(CatalogValidationError):
            service.create_author(actor, name=invalid_name, correlation_id=correlation_id)
        assert _events(correlation_id=correlation_id) == []

    correlation_id = uuid4()
    updated = service.update_author(
        actor,
        int(author.pk),
        name="  Пётр Иванов  ",
        correlation_id=correlation_id,
    )
    assert updated.name == "Пётр Иванов"
    updated_events = _events(correlation_id=correlation_id)
    assert [(e.action, e.payload) for e in updated_events] == [
        ("author.updated", {"changed_fields": ["name"]})
    ]

    correlation_id = uuid4()
    same = service.update_author(
        actor,
        int(author.pk),
        name="Пётр Иванов",
        correlation_id=correlation_id,
    )
    assert same.pk == author.pk
    assert _events(correlation_id=correlation_id)[0].payload == {"changed_fields": []}

    correlation_id = uuid4()
    archived = service.archive_author(actor, int(author.pk), correlation_id=correlation_id)
    assert archived.archived_at is not None
    archived_at = archived.archived_at
    archived_events = _events(correlation_id=correlation_id)
    assert [(e.action, e.payload) for e in archived_events] == [
        (
            "author.archived",
            {
                "archived_at_before": None,
                "archived_at_after": format_audit_datetime(archived_at),
            },
        )
    ]

    duplicate_archive_correlation = uuid4()
    duplicate_archived = service.archive_author(
        actor,
        int(author.pk),
        correlation_id=duplicate_archive_correlation,
    )
    assert duplicate_archived.pk == author.pk
    assert duplicate_archived.archived_at == archived_at
    assert duplicate_archived.name == "Пётр Иванов"
    assert _events(correlation_id=duplicate_archive_correlation) == []
    author.refresh_from_db()
    assert author.archived_at == archived_at

    restored_correlation = uuid4()
    restored = service.restore_author(
        actor,
        int(author.pk),
        correlation_id=restored_correlation,
    )
    assert restored.archived_at is None
    restored_events = _events(correlation_id=restored_correlation)
    assert [(e.action, e.payload) for e in restored_events] == [
        (
            "author.restored",
            {
                "archived_at_before": format_audit_datetime(archived_at),
                "archived_at_after": None,
            },
        )
    ]
    duplicate_restore_correlation = uuid4()
    duplicate_restored = service.restore_author(
        actor,
        int(author.pk),
        correlation_id=duplicate_restore_correlation,
    )
    assert duplicate_restored.pk == author.pk
    assert duplicate_restored.archived_at is None
    assert duplicate_restored.name == "Пётр Иванов"
    assert _events(correlation_id=duplicate_restore_correlation) == []
    with pytest.raises(CatalogNotFoundError):
        service.update_author(actor, 999_999, name="Нет", correlation_id=uuid4())

    # Category CRUD + archive keeps existing bibliographic links.
    category = service.create_category(
        actor,
        name="  Информатика  ",
        correlation_id=uuid4(),
    )
    assert category.name == "Информатика"
    category = service.update_category(
        actor,
        int(category.pk),
        name="Программирование",
        correlation_id=uuid4(),
    )
    assert category.name == "Программирование"
    book = service.create_book(
        actor,
        title="Книга с категорией",
        category_id=int(category.pk),
        correlation_id=uuid4(),
    )
    archive_correlation = uuid4()
    archived_category = service.archive_category(
        actor,
        int(category.pk),
        correlation_id=archive_correlation,
    )
    assert archived_category.archived_at is not None
    category_archived_at = archived_category.archived_at
    assert _events(correlation_id=archive_correlation)[0].action == "category.archived"
    duplicate_category_archive_correlation = uuid4()
    duplicate_archived_category = service.archive_category(
        actor,
        int(category.pk),
        correlation_id=duplicate_category_archive_correlation,
    )
    assert duplicate_archived_category.pk == category.pk
    assert duplicate_archived_category.archived_at == category_archived_at
    assert duplicate_archived_category.name == "Программирование"
    assert _events(correlation_id=duplicate_category_archive_correlation) == []
    category.refresh_from_db()
    assert category.archived_at == category_archived_at
    book.refresh_from_db()
    assert int(book.category_id) == int(category.pk)

    with pytest.raises(CatalogValidationError):
        service.create_book(
            actor,
            title="Нельзя с архивной категорией",
            category_id=int(category.pk),
            correlation_id=uuid4(),
        )
    # Keeping the existing archived category link while editing is allowed.
    edited = service.update_book(
        actor,
        int(book.pk),
        title="Книга с категорией: исправлено",
        category_id=int(category.pk),
        correlation_id=uuid4(),
    )
    assert edited.title == "Книга с категорией: исправлено"
    other_archived = make_category(name="Архивная другая")
    other_archived.archived_at = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    other_archived.save(update_fields=["archived_at"])
    with pytest.raises(CatalogValidationError):
        service.update_book(
            actor,
            int(book.pk),
            title="Смена на архивную",
            category_id=int(other_archived.pk),
            correlation_id=uuid4(),
        )

    restored_category_correlation = uuid4()
    restored_category = service.restore_category(
        actor,
        int(category.pk),
        correlation_id=restored_category_correlation,
    )
    assert restored_category.archived_at is None
    assert _events(correlation_id=restored_category_correlation)[0].action == "category.restored"
    duplicate_category_restore_correlation = uuid4()
    duplicate_restored_category = service.restore_category(
        actor,
        int(category.pk),
        correlation_id=duplicate_category_restore_correlation,
    )
    assert duplicate_restored_category.pk == category.pk
    assert duplicate_restored_category.archived_at is None
    assert duplicate_restored_category.name == "Программирование"
    assert _events(correlation_id=duplicate_category_restore_correlation) == []
    service.create_book(
        actor,
        title="После восстановления",
        category_id=int(category.pk),
        correlation_id=uuid4(),
    )


def test_book_validation_authors_isbn_and_archived_references() -> None:
    service = LocalCatalogService()
    actor = _librarian()
    category = make_category(name="Математика")
    author1 = make_author(name="Автор Один")
    author2 = make_author(name="Автор Два")

    with pytest.raises(CatalogValidationError) as title_error:
        service.create_book(
            actor,
            title="   ",
            category_id=int(category.pk),
            correlation_id=uuid4(),
        )
    _assert_validation_error(title_error.value, "title")

    with pytest.raises(CatalogValidationError) as category_error:
        service.create_book(
            actor,
            title="Без категории",
            category_id=0,
            correlation_id=uuid4(),
        )
    _assert_validation_error(category_error.value, "category")

    with pytest.raises(CatalogValidationError):
        service.create_book(
            actor,
            title="Несуществующая категория",
            category_id=999_999,
            correlation_id=uuid4(),
        )
    assert not Book.objects.filter(title="Без категории").exists()

    correlation_id = uuid4()
    no_authors = service.create_book(
        actor,
        title="  Без авторов  ",
        category_id=int(category.pk),
        isbn=" 978-0-000000-00-0 ",
        correlation_id=correlation_id,
    )
    assert no_authors.title == "Без авторов"
    assert no_authors.isbn == "978-0-000000-00-0"
    assert no_authors.authors.count() == 0
    assert _events(correlation_id=correlation_id)[0].payload == {
        "changed_fields": ["title", "category", "isbn", "authors"]
    }

    with_authors = service.create_book(
        actor,
        title="С авторами",
        category_id=int(category.pk),
        author_ids=[int(author1.pk), int(author2.pk), int(author1.pk)],
        isbn="",
        correlation_id=uuid4(),
    )
    assert set(with_authors.authors.values_list("id", flat=True)) == {
        int(author1.pk),
        int(author2.pk),
    }

    with pytest.raises(CatalogValidationError) as author_error:
        service.create_book(
            actor,
            title="Несуществующий автор",
            category_id=int(category.pk),
            author_ids=[999_999],
            correlation_id=uuid4(),
        )
    _assert_validation_error(author_error.value, "authors")

    # ISBN is optional and not unique across books; duplicates are allowed.
    service.create_book(
        actor,
        title="Тот же ISBN",
        category_id=int(category.pk),
        isbn="978-0-000000-00-0",
        correlation_id=uuid4(),
    )

    # Archived author cannot be newly selected, but an existing link survives
    # archive and can be kept while editing the book.
    linked = service.create_book(
        actor,
        title="Связана с будущим архивным автором",
        category_id=int(category.pk),
        author_ids=[int(author1.pk)],
        correlation_id=uuid4(),
    )
    service.archive_author(actor, int(author1.pk), correlation_id=uuid4())
    linked.refresh_from_db()
    assert set(linked.authors.values_list("id", flat=True)) == {int(author1.pk)}

    with pytest.raises(CatalogValidationError):
        service.create_book(
            actor,
            title="Новый с архивным автором",
            category_id=int(category.pk),
            author_ids=[int(author1.pk)],
            correlation_id=uuid4(),
        )

    # Re-link is allowed only because the book already links that archived author.
    updated = service.update_book(
        actor,
        int(linked.pk),
        title="Связана с архивным автором: правка",
        category_id=int(category.pk),
        author_ids=[int(author1.pk)],
        correlation_id=uuid4(),
    )
    assert updated.title == "Связана с архивным автором: правка"

    # Adding a different archived author (not linked before) is rejected.
    author3 = make_author(name="Архивный третий")
    service.archive_author(actor, int(author3.pk), correlation_id=uuid4())
    with pytest.raises(CatalogValidationError):
        service.update_book(
            actor,
            int(linked.pk),
            title="Добавить архивного",
            category_id=int(category.pk),
            author_ids=[int(author1.pk), int(author3.pk)],
            correlation_id=uuid4(),
        )

    # Archived book cannot be edited; a copy cannot be added to an archived book.
    service.set_book_archived_local(
        actor,
        int(with_authors.pk),
        archived=True,
        correlation_id=uuid4(),
    )
    with pytest.raises(CatalogConflictError):
        service.update_book(
            actor,
            int(with_authors.pk),
            title="Архивная правка",
            category_id=int(category.pk),
            correlation_id=uuid4(),
        )
    with pytest.raises(CatalogValidationError):
        service.create_book_copy(
            actor,
            book_id=int(with_authors.pk),
            inventory_number="ARCH-BOOK-COPY",
            correlation_id=uuid4(),
        )


def test_book_copy_validation_unique_conflict_and_metadata_update() -> None:
    service = LocalCatalogService()
    actor = _librarian()
    book = make_book(title="Книга для экземпляров")
    other_book = make_book(title="Другая книга")

    with pytest.raises(CatalogValidationError) as empty_error:
        service.create_book_copy(
            actor,
            book_id=int(book.pk),
            inventory_number="   ",
            correlation_id=uuid4(),
        )
    _assert_validation_error(empty_error.value, "inventory_number")
    with pytest.raises(CatalogValidationError):
        service.create_book_copy(
            actor,
            book_id=999_999,
            inventory_number="NO-BOOK",
            correlation_id=uuid4(),
        )

    correlation_id = uuid4()
    copy = service.create_book_copy(
        actor,
        book_id=int(book.pk),
        inventory_number="  INV-001  ",
        correlation_id=correlation_id,
    )
    assert copy.inventory_number == "INV-001"
    assert copy.status == BookCopy.Status.OK
    assert copy.archived_at is None
    created_events = _events(correlation_id=correlation_id)
    assert [(e.action, e.entity_type, e.payload) for e in created_events] == [
        (
            "book_copy.created",
            "book_copy",
            {"changed_fields": ["book", "inventory_number", "status"]},
        )
    ]

    # Duplicate trimmed value, including a padded variant, is a controlled
    # conflict with no row and no false audit event.
    duplicate_correlation = uuid4()
    with pytest.raises(CatalogConflictError):
        service.create_book_copy(
            actor,
            book_id=int(book.pk),
            inventory_number=" INV-001 ",
            correlation_id=duplicate_correlation,
        )
    assert _events(correlation_id=duplicate_correlation) == []
    assert BookCopy.objects.filter(inventory_number="INV-001").count() == 1

    second = service.create_book_copy(
        actor,
        book_id=int(book.pk),
        inventory_number="INV-002",
        correlation_id=uuid4(),
    )
    assert second.inventory_number == "INV-002"

    update_correlation = uuid4()
    updated = service.update_book_copy_metadata(
        actor,
        int(copy.pk),
        book_id=int(other_book.pk),
        inventory_number="  INV-010  ",
        correlation_id=update_correlation,
    )
    assert updated.inventory_number == "INV-010"
    assert int(updated.book_id) == int(other_book.pk)
    assert _events(correlation_id=update_correlation)[0].payload == {
        "changed_fields": ["book", "inventory_number"]
    }

    conflict_correlation = uuid4()
    with pytest.raises(CatalogConflictError):
        service.update_book_copy_metadata(
            actor,
            int(copy.pk),
            book_id=int(other_book.pk),
            inventory_number=" INV-002 ",
            correlation_id=conflict_correlation,
        )
    assert _events(correlation_id=conflict_correlation) == []
    copy.refresh_from_db()
    assert copy.inventory_number == "INV-010"

    with pytest.raises(CatalogValidationError):
        service.update_book_copy_metadata(
            actor,
            int(copy.pk),
            book_id=999_999,
            inventory_number="INV-010",
            correlation_id=uuid4(),
        )
    with pytest.raises(CatalogNotFoundError):
        service.update_book_copy_metadata(
            actor,
            999_999,
            book_id=int(other_book.pk),
            inventory_number="INV-999",
            correlation_id=uuid4(),
        )

    # Archive/restore local primitives are audited; repeated state is a no-op.
    archive_correlation = uuid4()
    archived = service.set_book_copy_archived_local(
        actor,
        int(copy.pk),
        archived=True,
        correlation_id=archive_correlation,
    )
    assert archived.archived_at is not None
    archived_at = archived.archived_at
    archive_events = _events(correlation_id=archive_correlation)
    assert len(archive_events) == 1
    assert archive_events[0].action == "book_copy.archived"
    assert archive_events[0].entity_type == "book_copy"
    assert archive_events[0].payload == {
        "archived_at_before": None,
        "archived_at_after": format_audit_datetime(archived_at),
    }
    duplicate_archive_correlation = uuid4()
    duplicate_archived = service.set_book_copy_archived_local(
        actor,
        int(copy.pk),
        archived=True,
        correlation_id=duplicate_archive_correlation,
    )
    assert duplicate_archived.pk == copy.pk
    assert duplicate_archived.archived_at == archived_at
    assert duplicate_archived.status == BookCopy.Status.OK
    assert duplicate_archived.inventory_number == "INV-010"
    assert int(duplicate_archived.book_id) == int(other_book.pk)
    assert _events(correlation_id=duplicate_archive_correlation) == []
    copy.refresh_from_db()
    assert copy.archived_at == archived_at
    with pytest.raises(CatalogNotFoundError):
        service.set_book_copy_archived_local(
            actor,
            999_999,
            archived=True,
            correlation_id=uuid4(),
        )
    with pytest.raises(CatalogConflictError):
        service.update_book_copy_metadata(
            actor,
            int(copy.pk),
            book_id=int(other_book.pk),
            inventory_number="INV-010",
            correlation_id=uuid4(),
        )
    restore_correlation = uuid4()
    restored = service.set_book_copy_archived_local(
        actor,
        int(copy.pk),
        archived=False,
        correlation_id=restore_correlation,
    )
    assert restored.archived_at is None
    assert _events(correlation_id=restore_correlation)[0].action == "book_copy.restored"
    duplicate_restore_correlation = uuid4()
    duplicate_restored = service.set_book_copy_archived_local(
        actor,
        int(copy.pk),
        archived=False,
        correlation_id=duplicate_restore_correlation,
    )
    assert duplicate_restored.pk == copy.pk
    assert duplicate_restored.archived_at is None
    assert duplicate_restored.status == BookCopy.Status.OK
    assert duplicate_restored.inventory_number == "INV-010"
    assert int(duplicate_restored.book_id) == int(other_book.pk)
    assert _events(correlation_id=duplicate_restore_correlation) == []
    copy.refresh_from_db()
    assert copy.archived_at is None


def test_inv15_fsm_matrix_persists_and_audits_on_postgresql() -> None:
    service = LocalCatalogService(recorder=DjangoAuditRecorder())
    actor = _librarian()
    statuses = ("OK", "DAMAGED", "LOST", "WRITTEN_OFF")
    allowed = {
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
    total_events_before = AuditEvent.objects.count()
    allowed_count = 0

    for status_before in statuses:
        for status_after in statuses:
            copy = make_book_copy(status=status_before)
            correlation_id = uuid4()
            if (status_before, status_after) in allowed:
                allowed_count += 1
                result = service.apply_copy_status_transition_local(
                    actor,
                    int(copy.pk),
                    target_status=status_after,
                    correlation_id=correlation_id,
                )
                assert result.status == status_after
                copy.refresh_from_db()
                assert copy.status == status_after
                events = _events(correlation_id=correlation_id)
                assert len(events) == 1
                event = events[0]
                assert event.action == "book_copy.status_changed"
                assert event.entity_type == "book_copy"
                assert event.entity_id == copy.pk
                assert event.payload == {
                    "status_before": status_before,
                    "status_after": status_after,
                }
            else:
                with pytest.raises(CatalogConflictError):
                    service.apply_copy_status_transition_local(
                        actor,
                        int(copy.pk),
                        target_status=status_after,
                        correlation_id=correlation_id,
                    )
                copy.refresh_from_db()
                assert copy.status == status_before
                assert _events(correlation_id=correlation_id) == []

    assert allowed_count == 9
    assert AuditEvent.objects.count() == total_events_before + 9

    # Invalid target/status, archived copies/books and missing ids are rejected.
    copy = make_book_copy(status="OK")
    with pytest.raises(CatalogValidationError):
        service.apply_copy_status_transition_local(
            actor,
            int(copy.pk),
            target_status="ON_LOAN",
            correlation_id=uuid4(),
        )
    with pytest.raises(CatalogNotFoundError):
        service.apply_copy_status_transition_local(
            actor,
            999_999,
            target_status="DAMAGED",
            correlation_id=uuid4(),
        )
    service.set_book_copy_archived_local(
        actor,
        int(copy.pk),
        archived=True,
        correlation_id=uuid4(),
    )
    with pytest.raises(CatalogConflictError):
        service.apply_copy_status_transition_local(
            actor,
            int(copy.pk),
            target_status="DAMAGED",
            correlation_id=uuid4(),
        )
    archived_book = make_book()
    book_copy = make_book_copy(book=archived_book)
    service.set_book_archived_local(
        actor,
        int(archived_book.pk),
        archived=True,
        correlation_id=uuid4(),
    )
    with pytest.raises(CatalogConflictError):
        service.apply_copy_status_transition_local(
            actor,
            int(book_copy.pk),
            target_status="DAMAGED",
            correlation_id=uuid4(),
        )


def test_loan_copy_status_helper_updates_fsm_without_extra_audit() -> None:
    service = LocalCatalogService()
    actor = _librarian()
    copy = make_book_copy(status="OK")

    before_count = AuditEvent.objects.count()
    result = service.apply_loan_copy_status_local(
        actor,
        int(copy.pk),
        target_status="DAMAGED",
        correlation_id=uuid4(),
    )
    assert result.status == "DAMAGED"
    copy.refresh_from_db()
    assert copy.status == "DAMAGED"
    assert AuditEvent.objects.count() == before_count

    # Same status (e.g. return of an OK copy) is a no-op with no FSM rejection.
    same = service.apply_loan_copy_status_local(
        actor,
        int(copy.pk),
        target_status="DAMAGED",
        correlation_id=uuid4(),
    )
    assert same.status == "DAMAGED"
    assert AuditEvent.objects.count() == before_count

    # Return/loss helper never accepts WRITTEN_OFF.
    with pytest.raises(CatalogValidationError):
        service.apply_loan_copy_status_local(
            actor,
            int(copy.pk),
            target_status="WRITTEN_OFF",
            correlation_id=uuid4(),
        )
    # DAMAGED -> LOST is allowed for loss.
    service.apply_loan_copy_status_local(
        actor,
        int(copy.pk),
        target_status="LOST",
        correlation_id=uuid4(),
    )
    copy.refresh_from_db()
    assert copy.status == "LOST"
    # LOST -> OK is allowed when a return is recorded.
    service.apply_loan_copy_status_local(
        actor,
        int(copy.pk),
        target_status="OK",
        correlation_id=uuid4(),
    )
    copy.refresh_from_db()
    assert copy.status == "OK"
    assert AuditEvent.objects.count() == before_count

    terminal = make_book_copy(status="WRITTEN_OFF")
    with pytest.raises(CatalogConflictError):
        service.apply_loan_copy_status_local(
            actor,
            int(terminal.pk),
            target_status="OK",
            correlation_id=uuid4(),
        )
    assert AuditEvent.objects.count() == before_count


def test_every_local_mutation_emits_exactly_one_audit_event() -> None:
    service = LocalCatalogService(recorder=DjangoAuditRecorder())
    actor = _librarian()
    actions: list[str] = []

    def track(correlation_id: UUID, expected_action: str) -> None:
        events = _events(correlation_id=correlation_id)
        assert len(events) == 1
        assert events[0].action == expected_action
        actions.append(expected_action)

    cid = uuid4()
    author = service.create_author(actor, name="Автор", correlation_id=cid)
    track(cid, "author.created")
    cid = uuid4()
    service.update_author(actor, int(author.pk), name="Автор 2", correlation_id=cid)
    track(cid, "author.updated")
    cid = uuid4()
    service.archive_author(actor, int(author.pk), correlation_id=cid)
    track(cid, "author.archived")
    cid = uuid4()
    service.restore_author(actor, int(author.pk), correlation_id=cid)
    track(cid, "author.restored")

    cid = uuid4()
    category = service.create_category(actor, name="Категория", correlation_id=cid)
    track(cid, "category.created")
    cid = uuid4()
    service.update_category(actor, int(category.pk), name="Категория 2", correlation_id=cid)
    track(cid, "category.updated")
    cid = uuid4()
    service.archive_category(actor, int(category.pk), correlation_id=cid)
    track(cid, "category.archived")
    cid = uuid4()
    service.restore_category(actor, int(category.pk), correlation_id=cid)
    track(cid, "category.restored")

    cid = uuid4()
    book = service.create_book(
        actor,
        title="Книга",
        category_id=int(category.pk),
        correlation_id=cid,
    )
    track(cid, "book.created")
    cid = uuid4()
    service.update_book(
        actor,
        int(book.pk),
        title="Книга 2",
        category_id=int(category.pk),
        correlation_id=cid,
    )
    track(cid, "book.updated")
    cid = uuid4()
    service.set_book_archived_local(actor, int(book.pk), archived=True, correlation_id=cid)
    track(cid, "book.archived")
    cid = uuid4()
    service.set_book_archived_local(actor, int(book.pk), archived=False, correlation_id=cid)
    track(cid, "book.restored")

    cid = uuid4()
    copy = service.create_book_copy(
        actor,
        book_id=int(book.pk),
        inventory_number="AUDIT-1",
        correlation_id=cid,
    )
    track(cid, "book_copy.created")
    cid = uuid4()
    service.update_book_copy_metadata(
        actor,
        int(copy.pk),
        book_id=int(book.pk),
        inventory_number="AUDIT-2",
        correlation_id=cid,
    )
    track(cid, "book_copy.updated")
    cid = uuid4()
    service.apply_copy_status_transition_local(
        actor,
        int(copy.pk),
        target_status="DAMAGED",
        correlation_id=cid,
    )
    track(cid, "book_copy.status_changed")
    cid = uuid4()
    service.set_book_copy_archived_local(actor, int(copy.pk), archived=True, correlation_id=cid)
    track(cid, "book_copy.archived")
    cid = uuid4()
    service.set_book_copy_archived_local(actor, int(copy.pk), archived=False, correlation_id=cid)
    track(cid, "book_copy.restored")

    assert len(actions) == 17


def test_real_recorder_failure_rolls_back_mutation_and_event() -> None:
    actor = _librarian()

    class FailingAfterWriteRecorder(DjangoAuditRecorder):
        def record(
            self,
            *,
            actor: AbstractBaseUser | None,
            action: str,
            entity_type: str,
            entity_id: int,
            correlation_id: UUID,
            payload: Mapping[str, object],
            occurred_at: datetime | None = None,
        ) -> AuditEvent:
            # Let the real recorder validate/write, then fail before commit.
            super().record(
                actor=actor,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                correlation_id=correlation_id,
                payload=payload,
                occurred_at=occurred_at,
            )
            raise RuntimeError("simulated audit failure after write")

    service = LocalCatalogService(recorder=FailingAfterWriteRecorder())
    before_events = AuditEvent.objects.count()
    with pytest.raises(RuntimeError):
        service.create_author(actor, name="Откатанный автор", correlation_id=uuid4())
    assert not Author.objects.filter(name="Откатанный автор").exists()
    assert AuditEvent.objects.count() == before_events

    # Same guarantee for a copy mutation and a status transition.
    book = make_book()
    with pytest.raises(RuntimeError):
        service.create_book_copy(
            actor,
            book_id=int(book.pk),
            inventory_number="ROLLBACK-COPY",
            correlation_id=uuid4(),
        )
    assert not BookCopy.objects.filter(inventory_number="ROLLBACK-COPY").exists()
    assert AuditEvent.objects.count() == before_events

    copy = make_book_copy(status="OK")
    with pytest.raises(RuntimeError):
        service.apply_copy_status_transition_local(
            actor,
            int(copy.pk),
            target_status="DAMAGED",
            correlation_id=uuid4(),
        )
    copy.refresh_from_db()
    assert copy.status == "OK"
    assert AuditEvent.objects.count() == before_events

    # Validation/conflict failures never leave false events either.
    real_service = LocalCatalogService(recorder=DjangoAuditRecorder())
    with pytest.raises(CatalogError):
        real_service.create_author(actor, name=" ", correlation_id=uuid4())
    assert AuditEvent.objects.count() == before_events
    existing = make_book_copy(inventory_number="DUP-REAL")
    with pytest.raises(CatalogConflictError):
        real_service.create_book_copy(
            actor,
            book_id=int(existing.book_id),
            inventory_number=" DUP-REAL ",
            correlation_id=uuid4(),
        )
    assert AuditEvent.objects.count() == before_events


def test_archive_operations_are_local_and_do_not_delete_rows() -> None:
    service = LocalCatalogService()
    actor = _librarian()
    category = make_category()
    book = make_book(category=category)
    copy = make_book_copy(book=book)
    author = make_author()
    book.authors.add(author)

    service.archive_author(actor, int(author.pk), correlation_id=uuid4())
    service.archive_category(actor, int(category.pk), correlation_id=uuid4())
    service.set_book_archived_local(actor, int(book.pk), archived=True, correlation_id=uuid4())
    service.set_book_copy_archived_local(actor, int(copy.pk), archived=True, correlation_id=uuid4())

    assert Author.objects.filter(pk=author.pk, archived_at__isnull=False).exists()
    assert Category.objects.filter(pk=category.pk, archived_at__isnull=False).exists()
    assert Book.objects.filter(pk=book.pk, archived_at__isnull=False).exists()
    assert BookCopy.objects.filter(pk=copy.pk, archived_at__isnull=False).exists()
    book.refresh_from_db()
    assert set(book.authors.values_list("id", flat=True)) == {int(author.pk)}

    # The local API intentionally exposes no hard-delete operations.
    for forbidden_name in (
        "delete_author",
        "delete_category",
        "delete_book",
        "delete_book_copy",
    ):
        assert not hasattr(service, forbidden_name)


def test_archive_and_restore_are_idempotent_noops_for_all_catalog_entities() -> None:
    service = LocalCatalogService(recorder=DjangoAuditRecorder())
    actor = _librarian()
    author = make_author(name="Автор для no-op")
    category = make_category(name="Категория для no-op")
    book = make_book(
        title="Книга для no-op",
        category=category,
        isbn="NOOP-ISBN",
        authors=[author],
    )
    copy = make_book_copy(
        book=book,
        inventory_number="NOOP-INV-1",
        status=BookCopy.Status.DAMAGED,
    )

    # Author: real transition -> one event; repeat archive/restore -> no-op.
    events_before = AuditEvent.objects.count()
    author_archive_cid = uuid4()
    archived_author = service.archive_author(
        actor, int(author.pk), correlation_id=author_archive_cid
    )
    assert archived_author.archived_at is not None
    author_archived_at = archived_author.archived_at
    assert [
        (event.action, event.entity_type, event.entity_id)
        for event in _events(correlation_id=author_archive_cid)
    ] == [("author.archived", "author", int(author.pk))]
    assert AuditEvent.objects.count() == events_before + 1

    author_noop_archive_cid = uuid4()
    repeat_archived_author = service.archive_author(
        actor, int(author.pk), correlation_id=author_noop_archive_cid
    )
    assert repeat_archived_author.pk == author.pk
    assert repeat_archived_author.archived_at == author_archived_at
    assert repeat_archived_author.name == "Автор для no-op"
    assert _events(correlation_id=author_noop_archive_cid) == []
    assert AuditEvent.objects.count() == events_before + 1
    author.refresh_from_db()
    assert author.archived_at == author_archived_at
    assert author.name == "Автор для no-op"

    author_restore_cid = uuid4()
    restored_author = service.restore_author(
        actor, int(author.pk), correlation_id=author_restore_cid
    )
    assert restored_author.archived_at is None
    assert [
        (event.action, event.entity_type, event.entity_id)
        for event in _events(correlation_id=author_restore_cid)
    ] == [("author.restored", "author", int(author.pk))]
    assert AuditEvent.objects.count() == events_before + 2

    author_noop_restore_cid = uuid4()
    repeat_restored_author = service.restore_author(
        actor, int(author.pk), correlation_id=author_noop_restore_cid
    )
    assert repeat_restored_author.pk == author.pk
    assert repeat_restored_author.archived_at is None
    assert repeat_restored_author.name == "Автор для no-op"
    assert _events(correlation_id=author_noop_restore_cid) == []
    assert AuditEvent.objects.count() == events_before + 2
    author.refresh_from_db()
    assert author.archived_at is None
    assert author.name == "Автор для no-op"

    # Category: real transition -> one event; repeat archive/restore -> no-op.
    events_before = AuditEvent.objects.count()
    category_archive_cid = uuid4()
    archived_category = service.archive_category(
        actor, int(category.pk), correlation_id=category_archive_cid
    )
    assert archived_category.archived_at is not None
    category_archived_at = archived_category.archived_at
    assert [
        (event.action, event.entity_type, event.entity_id)
        for event in _events(correlation_id=category_archive_cid)
    ] == [("category.archived", "category", int(category.pk))]
    assert AuditEvent.objects.count() == events_before + 1

    category_noop_archive_cid = uuid4()
    repeat_archived_category = service.archive_category(
        actor, int(category.pk), correlation_id=category_noop_archive_cid
    )
    assert repeat_archived_category.pk == category.pk
    assert repeat_archived_category.archived_at == category_archived_at
    assert repeat_archived_category.name == "Категория для no-op"
    assert _events(correlation_id=category_noop_archive_cid) == []
    assert AuditEvent.objects.count() == events_before + 1
    category.refresh_from_db()
    assert category.archived_at == category_archived_at
    assert category.name == "Категория для no-op"

    category_restore_cid = uuid4()
    restored_category = service.restore_category(
        actor, int(category.pk), correlation_id=category_restore_cid
    )
    assert restored_category.archived_at is None
    assert [
        (event.action, event.entity_type, event.entity_id)
        for event in _events(correlation_id=category_restore_cid)
    ] == [("category.restored", "category", int(category.pk))]
    assert AuditEvent.objects.count() == events_before + 2

    category_noop_restore_cid = uuid4()
    repeat_restored_category = service.restore_category(
        actor, int(category.pk), correlation_id=category_noop_restore_cid
    )
    assert repeat_restored_category.pk == category.pk
    assert repeat_restored_category.archived_at is None
    assert repeat_restored_category.name == "Категория для no-op"
    assert _events(correlation_id=category_noop_restore_cid) == []
    assert AuditEvent.objects.count() == events_before + 2
    category.refresh_from_db()
    assert category.archived_at is None
    assert category.name == "Категория для no-op"

    # Book: real transition -> one event; repeat archive/restore -> no-op.
    events_before = AuditEvent.objects.count()
    book_archive_cid = uuid4()
    archived_book = service.set_book_archived_local(
        actor, int(book.pk), archived=True, correlation_id=book_archive_cid
    )
    assert archived_book.archived_at is not None
    book_archived_at = archived_book.archived_at
    assert [
        (event.action, event.entity_type, event.entity_id)
        for event in _events(correlation_id=book_archive_cid)
    ] == [("book.archived", "book", int(book.pk))]
    assert AuditEvent.objects.count() == events_before + 1

    book_noop_archive_cid = uuid4()
    repeat_archived_book = service.set_book_archived_local(
        actor, int(book.pk), archived=True, correlation_id=book_noop_archive_cid
    )
    assert repeat_archived_book.pk == book.pk
    assert repeat_archived_book.archived_at == book_archived_at
    assert repeat_archived_book.title == "Книга для no-op"
    assert repeat_archived_book.isbn == "NOOP-ISBN"
    assert int(repeat_archived_book.category_id) == int(category.pk)
    assert set(repeat_archived_book.authors.values_list("id", flat=True)) == {int(author.pk)}
    assert _events(correlation_id=book_noop_archive_cid) == []
    assert AuditEvent.objects.count() == events_before + 1
    book.refresh_from_db()
    assert book.archived_at == book_archived_at
    assert book.title == "Книга для no-op"
    assert book.isbn == "NOOP-ISBN"
    assert int(book.category_id) == int(category.pk)
    assert set(book.authors.values_list("id", flat=True)) == {int(author.pk)}

    book_restore_cid = uuid4()
    restored_book = service.set_book_archived_local(
        actor, int(book.pk), archived=False, correlation_id=book_restore_cid
    )
    assert restored_book.archived_at is None
    assert [
        (event.action, event.entity_type, event.entity_id)
        for event in _events(correlation_id=book_restore_cid)
    ] == [("book.restored", "book", int(book.pk))]
    assert AuditEvent.objects.count() == events_before + 2

    book_noop_restore_cid = uuid4()
    repeat_restored_book = service.set_book_archived_local(
        actor, int(book.pk), archived=False, correlation_id=book_noop_restore_cid
    )
    assert repeat_restored_book.pk == book.pk
    assert repeat_restored_book.archived_at is None
    assert repeat_restored_book.title == "Книга для no-op"
    assert repeat_restored_book.isbn == "NOOP-ISBN"
    assert int(repeat_restored_book.category_id) == int(category.pk)
    assert set(repeat_restored_book.authors.values_list("id", flat=True)) == {int(author.pk)}
    assert _events(correlation_id=book_noop_restore_cid) == []
    assert AuditEvent.objects.count() == events_before + 2
    book.refresh_from_db()
    assert book.archived_at is None
    assert book.title == "Книга для no-op"
    assert book.isbn == "NOOP-ISBN"
    assert int(book.category_id) == int(category.pk)
    assert set(book.authors.values_list("id", flat=True)) == {int(author.pk)}

    # BookCopy: real transition -> one event; repeat archive/restore -> no-op.
    events_before = AuditEvent.objects.count()
    copy_archive_cid = uuid4()
    archived_copy = service.set_book_copy_archived_local(
        actor, int(copy.pk), archived=True, correlation_id=copy_archive_cid
    )
    assert archived_copy.archived_at is not None
    copy_archived_at = archived_copy.archived_at
    assert [
        (event.action, event.entity_type, event.entity_id)
        for event in _events(correlation_id=copy_archive_cid)
    ] == [("book_copy.archived", "book_copy", int(copy.pk))]
    assert AuditEvent.objects.count() == events_before + 1

    copy_noop_archive_cid = uuid4()
    repeat_archived_copy = service.set_book_copy_archived_local(
        actor, int(copy.pk), archived=True, correlation_id=copy_noop_archive_cid
    )
    assert repeat_archived_copy.pk == copy.pk
    assert repeat_archived_copy.archived_at == copy_archived_at
    assert repeat_archived_copy.inventory_number == "NOOP-INV-1"
    assert repeat_archived_copy.status == BookCopy.Status.DAMAGED
    assert int(repeat_archived_copy.book_id) == int(book.pk)
    assert _events(correlation_id=copy_noop_archive_cid) == []
    assert AuditEvent.objects.count() == events_before + 1
    copy.refresh_from_db()
    assert copy.archived_at == copy_archived_at
    assert copy.inventory_number == "NOOP-INV-1"
    assert copy.status == BookCopy.Status.DAMAGED
    assert int(copy.book_id) == int(book.pk)

    copy_restore_cid = uuid4()
    restored_copy = service.set_book_copy_archived_local(
        actor, int(copy.pk), archived=False, correlation_id=copy_restore_cid
    )
    assert restored_copy.archived_at is None
    assert [
        (event.action, event.entity_type, event.entity_id)
        for event in _events(correlation_id=copy_restore_cid)
    ] == [("book_copy.restored", "book_copy", int(copy.pk))]
    assert AuditEvent.objects.count() == events_before + 2

    copy_noop_restore_cid = uuid4()
    repeat_restored_copy = service.set_book_copy_archived_local(
        actor, int(copy.pk), archived=False, correlation_id=copy_noop_restore_cid
    )
    assert repeat_restored_copy.pk == copy.pk
    assert repeat_restored_copy.archived_at is None
    assert repeat_restored_copy.inventory_number == "NOOP-INV-1"
    assert repeat_restored_copy.status == BookCopy.Status.DAMAGED
    assert int(repeat_restored_copy.book_id) == int(book.pk)
    assert _events(correlation_id=copy_noop_restore_cid) == []
    assert AuditEvent.objects.count() == events_before + 2
    copy.refresh_from_db()
    assert copy.archived_at is None
    assert copy.inventory_number == "NOOP-INV-1"
    assert copy.status == BookCopy.Status.DAMAGED
    assert int(copy.book_id) == int(book.pk)


def test_archive_and_restore_noops_still_require_catalog_permission() -> None:
    service = LocalCatalogService(recorder=DjangoAuditRecorder())
    librarian = _librarian()
    reader = make_user(role="reader")
    author = make_author(name="Автор прав")
    category = make_category(name="Категория прав")
    book = make_book(title="Книга прав", category=category)
    copy = make_book_copy(book=book, inventory_number="PERM-NOOP-1")

    service.archive_author(librarian, int(author.pk), correlation_id=uuid4())
    service.archive_category(librarian, int(category.pk), correlation_id=uuid4())
    service.set_book_archived_local(librarian, int(book.pk), archived=True, correlation_id=uuid4())
    service.set_book_copy_archived_local(
        librarian, int(copy.pk), archived=True, correlation_id=uuid4()
    )
    author.refresh_from_db()
    category.refresh_from_db()
    book.refresh_from_db()
    copy.refresh_from_db()
    author_archived_at = author.archived_at
    category_archived_at = category.archived_at
    book_archived_at = book.archived_at
    copy_archived_at = copy.archived_at
    events_before = AuditEvent.objects.count()
    author_denied_cid = uuid4()
    with pytest.raises(CatalogPermissionError):
        service.archive_author(reader, int(author.pk), correlation_id=author_denied_cid)
    assert _events(correlation_id=author_denied_cid) == []
    category_denied_cid = uuid4()
    with pytest.raises(CatalogPermissionError):
        service.archive_category(reader, int(category.pk), correlation_id=category_denied_cid)
    assert _events(correlation_id=category_denied_cid) == []
    book_denied_cid = uuid4()
    with pytest.raises(CatalogPermissionError):
        service.set_book_archived_local(
            reader, int(book.pk), archived=True, correlation_id=book_denied_cid
        )
    assert _events(correlation_id=book_denied_cid) == []
    copy_denied_cid = uuid4()
    with pytest.raises(CatalogPermissionError):
        service.set_book_copy_archived_local(
            reader, int(copy.pk), archived=True, correlation_id=copy_denied_cid
        )
    assert _events(correlation_id=copy_denied_cid) == []
    assert AuditEvent.objects.count() == events_before
    author.refresh_from_db()
    category.refresh_from_db()
    book.refresh_from_db()
    copy.refresh_from_db()
    assert author.archived_at == author_archived_at
    assert category.archived_at == category_archived_at
    assert book.archived_at == book_archived_at
    assert copy.archived_at == copy_archived_at

    service.restore_author(librarian, int(author.pk), correlation_id=uuid4())
    service.restore_category(librarian, int(category.pk), correlation_id=uuid4())
    service.set_book_archived_local(librarian, int(book.pk), archived=False, correlation_id=uuid4())
    service.set_book_copy_archived_local(
        librarian, int(copy.pk), archived=False, correlation_id=uuid4()
    )
    events_before = AuditEvent.objects.count()
    author_restore_denied_cid = uuid4()
    with pytest.raises(CatalogPermissionError):
        service.restore_author(reader, int(author.pk), correlation_id=author_restore_denied_cid)
    assert _events(correlation_id=author_restore_denied_cid) == []
    category_restore_denied_cid = uuid4()
    with pytest.raises(CatalogPermissionError):
        service.restore_category(
            reader, int(category.pk), correlation_id=category_restore_denied_cid
        )
    assert _events(correlation_id=category_restore_denied_cid) == []
    book_restore_denied_cid = uuid4()
    with pytest.raises(CatalogPermissionError):
        service.set_book_archived_local(
            reader, int(book.pk), archived=False, correlation_id=book_restore_denied_cid
        )
    assert _events(correlation_id=book_restore_denied_cid) == []
    copy_restore_denied_cid = uuid4()
    with pytest.raises(CatalogPermissionError):
        service.set_book_copy_archived_local(
            reader, int(copy.pk), archived=False, correlation_id=copy_restore_denied_cid
        )
    assert _events(correlation_id=copy_restore_denied_cid) == []
    assert AuditEvent.objects.count() == events_before
    author.refresh_from_db()
    category.refresh_from_db()
    book.refresh_from_db()
    copy.refresh_from_db()
    assert author.archived_at is None
    assert category.archived_at is None
    assert book.archived_at is None
    assert copy.archived_at is None


def test_recorder_contract_rejects_unknown_or_missing_fields_via_real_recorder() -> None:
    recorder = DjangoAuditRecorder()
    actor = _librarian()
    with pytest.raises(AuditContractError):
        recorder.record(
            actor=actor,
            action="author.created",
            entity_type="author",
            entity_id=1,
            correlation_id=uuid4(),
            payload={"changed_fields": ["name"], "extra": "forbidden"},
        )
    assert AuditEvent.objects.count() == 0
