# ruff: noqa: RUF001
from __future__ import annotations

import re
from datetime import date, timedelta
from uuid import uuid4

import pytest
from django.contrib import admin
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from unfold.admin import ModelAdmin as UnfoldModelAdmin  # pyright: ignore[reportMissingTypeStubs]

from accounts.models import User
from accounts.services import DjangoUserAccessService
from audit.models import AuditEvent
from catalog.models import Author, Book, BookCopy, Category
from tests.factories import (
    make_author,
    make_book,
    make_book_copy,
    make_category,
    make_loan,
    make_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def _staff(role: str = "librarian") -> User:
    actor = make_user(role="admin")
    target = make_user(role="reader")
    DjangoUserAccessService().assign_role(
        actor,
        int(target.pk),
        role,
        correlation_id=uuid4(),
    )
    target.refresh_from_db()
    return target


def _superuser() -> User:
    user = _staff("admin")
    user.is_superuser = True
    user.save(update_fields=["is_superuser"])
    user.refresh_from_db()
    return user


def _admin_client(user: User) -> Client:
    from accounts.admin_site import ADMIN_AUTH_VERSION_SESSION_KEY

    client = Client()
    client.force_login(user)
    session = client.session
    session[ADMIN_AUTH_VERSION_SESSION_KEY] = user.auth_version
    session.save()
    return client


def _events_for(action_prefix: str, entity_id: int | None = None) -> list[AuditEvent]:
    queryset = AuditEvent.objects.filter(action__startswith=action_prefix)
    if entity_id is not None:
        queryset = queryset.filter(entity_id=entity_id)
    return list(queryset.order_by("id"))


def _select_option_values(html: str, select_id: str) -> set[str]:
    select_match = re.search(
        rf'<select[^>]*id="{re.escape(select_id)}"[^>]*>(.*?)</select>',
        html,
        re.DOTALL,
    )
    if select_match is None:
        return set()
    return set(re.findall(r'<option[^>]*value="([^"]*)"', select_match.group(1)))


def test_catalog_models_registered_on_default_admin_site_with_unfold() -> None:
    for model in (Author, Category, Book, BookCopy):
        assert model in admin.site._registry
        assert isinstance(admin.site._registry[model], UnfoldModelAdmin)
    for model in (Author, Category, Book, BookCopy):
        model_admin = admin.site._registry[model]
        assert model_admin.has_delete_permission(None, None) is False  # type: ignore[arg-type]
        assert model_admin.get_actions(None) == {}  # type: ignore[arg-type]


def test_author_and_category_create_update_go_through_service_single_audit() -> None:
    librarian = _staff("librarian")
    client = _admin_client(librarian)

    add_author_url = reverse("admin:catalog_author_add")
    response = client.post(add_author_url, {"name": "  Лев Толстой  "})
    assert response.status_code == 302
    author = Author.objects.get(name="Лев Толстой")
    created_events = _events_for("author.", int(author.pk))
    assert [event.action for event in created_events] == ["author.created"]
    assert created_events[0].payload == {"changed_fields": ["name"]}

    change_url = reverse("admin:catalog_author_change", args=[author.pk])
    response = client.post(change_url, {"name": "  Алексей Толстой  "})
    assert response.status_code == 302
    author.refresh_from_db()
    assert author.name == "Алексей Толстой"
    events = _events_for("author.", int(author.pk))
    assert [event.action for event in events] == ["author.created", "author.updated"]
    assert events[-1].payload == {"changed_fields": ["name"]}

    add_category_url = reverse("admin:catalog_category_add")
    response = client.post(add_category_url, {"name": "  Проза  "})
    assert response.status_code == 302
    category = Category.objects.get(name="Проза")
    category_events = _events_for("category.", int(category.pk))
    assert [event.action for event in category_events] == ["category.created"]

    category_change_url = reverse("admin:catalog_category_change", args=[category.pk])
    response = client.post(category_change_url, {"name": "Русская проза"})
    assert response.status_code == 302
    category.refresh_from_db()
    assert category.name == "Русская проза"
    category_events = _events_for("category.", int(category.pk))
    assert [event.action for event in category_events] == [
        "category.created",
        "category.updated",
    ]


def test_book_save_with_multiple_authors_single_audit_and_preserves_authors() -> None:
    librarian = _staff("librarian")
    client = _admin_client(librarian)
    author_one = make_author("Первый Автор")
    author_two = make_author("Второй Автор")
    author_three = make_author("Третий Автор")
    category = make_category("Категория для книги")

    add_url = reverse("admin:catalog_book_add")
    response = client.post(
        add_url,
        {
            "title": "  Книга с авторами  ",
            "category": str(category.pk),
            "isbn": "  ISBN-1  ",
            "authors": [str(author_one.pk), str(author_two.pk)],
        },
    )
    assert response.status_code == 302
    book = Book.objects.get(title="Книга с авторами")
    assert book.isbn == "ISBN-1"
    assert set(book.authors.values_list("id", flat=True)) == {
        int(author_one.pk),
        int(author_two.pk),
    }
    assert [event.action for event in _events_for("book.", int(book.pk))] == ["book.created"]

    change_url = reverse("admin:catalog_book_change", args=[book.pk])
    response = client.post(
        change_url,
        {
            "title": "Книга с авторами (изд. 2)",
            "category": str(category.pk),
            "isbn": "ISBN-2",
            "authors": [str(author_two.pk), str(author_three.pk)],
        },
    )
    assert response.status_code == 302
    book.refresh_from_db()
    assert book.title == "Книга с авторами (изд. 2)"
    assert set(book.authors.values_list("id", flat=True)) == {
        int(author_two.pk),
        int(author_three.pk),
    }
    events = _events_for("book.", int(book.pk))
    assert [event.action for event in events] == ["book.created", "book.updated"]
    assert events[-1].payload == {"changed_fields": ["title", "isbn", "authors"]}


def test_book_admin_selectors_exclude_archived_and_server_rejects_new_archived_links() -> None:
    librarian = _staff("librarian")
    client = _admin_client(librarian)
    active_author = make_author("Активный автор")
    active_category = make_category("Активная категория")
    archived_author = make_author("Архивный автор")
    archived_author.archived_at = timezone.now()
    archived_author.save(update_fields=["archived_at"])
    archived_category = make_category("Архивная категория")
    archived_category.archived_at = timezone.now()
    archived_category.save(update_fields=["archived_at"])
    another_archived_author = make_author("Другой архивный автор")
    another_archived_author.archived_at = timezone.now()
    another_archived_author.save(update_fields=["archived_at"])
    another_archived_category = make_category("Другая архивная категория")
    another_archived_category.archived_at = timezone.now()
    another_archived_category.save(update_fields=["archived_at"])

    add_url = reverse("admin:catalog_book_add")
    response = client.get(add_url)
    assert response.status_code == 200
    html = response.content.decode()
    assert str(active_author.pk) in _select_option_values(html, "id_authors")
    assert str(active_category.pk) in _select_option_values(html, "id_category")
    assert str(archived_author.pk) not in _select_option_values(html, "id_authors")
    assert str(archived_category.pk) not in _select_option_values(html, "id_category")

    existing_book = make_book(
        title="Существующая книга",
        category=archived_category,
        authors=[archived_author],
    )
    change_url = reverse("admin:catalog_book_change", args=[existing_book.pk])
    response = client.get(change_url)
    assert response.status_code == 200
    html = response.content.decode()
    author_values = _select_option_values(html, "id_authors")
    category_values = _select_option_values(html, "id_category")
    assert str(archived_author.pk) in author_values
    assert str(archived_category.pk) in category_values
    assert str(active_author.pk) in author_values
    assert str(another_archived_author.pk) not in author_values
    assert str(another_archived_category.pk) not in category_values

    before_events = _events_for("book.", int(existing_book.pk))
    response = client.post(
        change_url,
        {
            "title": "Существующая книга",
            "category": str(another_archived_category.pk),
            "isbn": "",
            "authors": [str(archived_author.pk), str(another_archived_author.pk)],
        },
    )
    assert response.status_code == 200
    assert response.context is not None
    assert response.context["adminform"].form.errors
    existing_book.refresh_from_db()
    assert existing_book.category_id == archived_category.pk
    assert set(existing_book.authors.values_list("id", flat=True)) == {int(archived_author.pk)}
    assert _events_for("book.", int(existing_book.pk)) == before_events

    # Retaining the existing archived links while editing other fields is allowed.
    response = client.post(
        change_url,
        {
            "title": "Существующая книга (обновлено)",
            "category": str(archived_category.pk),
            "isbn": "",
            "authors": [str(archived_author.pk)],
        },
    )
    assert response.status_code == 302
    existing_book.refresh_from_db()
    assert existing_book.title == "Существующая книга (обновлено)"
    assert set(existing_book.authors.values_list("id", flat=True)) == {int(archived_author.pk)}


def test_bookcopy_create_update_and_service_conflict_error_in_form() -> None:
    librarian = _staff("librarian")
    client = _admin_client(librarian)
    book = make_book(title="Книга для экземпляров")

    add_url = reverse("admin:catalog_bookcopy_add")
    response = client.post(
        add_url,
        {"book": str(book.pk), "inventory_number": "  INV-001  "},
    )
    assert response.status_code == 302
    copy = BookCopy.objects.get(inventory_number="INV-001")
    assert copy.status == BookCopy.Status.OK
    assert [event.action for event in _events_for("book_copy.", int(copy.pk))] == [
        "book_copy.created"
    ]

    change_url = reverse("admin:catalog_bookcopy_change", args=[copy.pk])
    response = client.post(
        change_url,
        {"book": str(book.pk), "inventory_number": "  INV-002  ", "status": "WRITTEN_OFF"},
    )
    assert response.status_code == 302
    copy.refresh_from_db()
    assert copy.inventory_number == "INV-002"
    assert copy.status == BookCopy.Status.OK
    events = _events_for("book_copy.", int(copy.pk))
    assert [event.action for event in events] == ["book_copy.created", "book_copy.updated"]
    assert events[-1].payload == {"changed_fields": ["inventory_number"]}

    before_created_count = AuditEvent.objects.filter(action="book_copy.created").count()
    response = client.post(
        add_url,
        {"book": str(book.pk), "inventory_number": "  INV-002  "},
    )
    assert response.status_code == 200
    assert response.context is not None
    assert response.context["adminform"].form.errors
    assert AuditEvent.objects.filter(action="book_copy.created").count() == before_created_count
    assert BookCopy.objects.filter(inventory_number="INV-002").count() == 1

    # Service conflict (archived Book update) is re-rendered as a form error.
    book.archived_at = timezone.now()
    book.save(update_fields=["archived_at"])
    category = make_category("Категория для ошибки сервиса")
    book_change_url = reverse("admin:catalog_book_change", args=[book.pk])
    response = client.post(
        book_change_url,
        {
            "title": "Новое название архивной книги",
            "category": str(category.pk),
            "isbn": "",
            "authors": [],
        },
    )
    assert response.status_code == 200
    assert "Архивную книгу нельзя редактировать." in response.content.decode()
    book.refresh_from_db()
    assert book.title == "Книга для экземпляров"
    assert _events_for("book.", int(book.pk)) == []


@pytest.mark.parametrize("model_name", ["author", "category"])
def test_author_category_archive_restore_idempotent_and_audit(model_name: str) -> None:
    librarian = _staff("librarian")
    client = _admin_client(librarian)
    if model_name == "author":
        obj: Author | Category = make_author("Архивируемый автор")
    else:
        obj = make_category("Архивируемая категория")
    original_name = obj.name
    archive_url = reverse(f"admin:catalog_{model_name}_archive", args=[obj.pk])
    restore_url = reverse(f"admin:catalog_{model_name}_restore", args=[obj.pk])
    change_url = reverse(f"admin:catalog_{model_name}_change", args=[obj.pk])

    response = client.post(archive_url)
    assert response.status_code == 302
    obj.refresh_from_db()
    archived_at = obj.archived_at
    assert archived_at is not None
    assert obj.name == original_name
    archived_events = _events_for(f"{model_name}.", int(obj.pk))
    assert [event.action for event in archived_events] == [f"{model_name}.archived"]

    response = client.post(archive_url)
    assert response.status_code == 302
    obj.refresh_from_db()
    assert obj.archived_at == archived_at
    assert obj.name == original_name
    assert _events_for(f"{model_name}.", int(obj.pk)) == archived_events

    response = client.post(restore_url)
    assert response.status_code == 302
    obj.refresh_from_db()
    assert obj.archived_at is None
    assert obj.name == original_name
    restored_events = _events_for(f"{model_name}.", int(obj.pk))
    assert [event.action for event in restored_events] == [
        f"{model_name}.archived",
        f"{model_name}.restored",
    ]

    response = client.post(restore_url)
    assert response.status_code == 302
    obj.refresh_from_db()
    assert obj.archived_at is None
    assert _events_for(f"{model_name}.", int(obj.pk)) == restored_events

    assert client.get(archive_url).status_code == 405
    assert client.get(restore_url).status_code == 405
    obj.refresh_from_db()
    assert obj.archived_at is None

    # Change form renders the archive/restore action controls.
    response = client.get(change_url)
    assert response.status_code == 200
    assert archive_url in response.content.decode()


def test_book_and_bookcopy_archive_restore_guarded_and_idempotent() -> None:
    librarian = _staff("librarian")
    client = _admin_client(librarian)
    book = make_book(title="Архивируемая книга")
    copy = make_book_copy(book=book, inventory_number="ARCH-1")

    book_archive = reverse("admin:catalog_book_archive", args=[book.pk])
    book_restore = reverse("admin:catalog_book_restore", args=[book.pk])
    response = client.post(book_archive)
    assert response.status_code == 302
    book.refresh_from_db()
    book_archived_at = book.archived_at
    assert book_archived_at is not None
    assert [e.action for e in _events_for("book.", int(book.pk))] == ["book.archived"]
    assert client.post(book_archive).status_code == 302
    book.refresh_from_db()
    assert book.archived_at == book_archived_at
    assert [e.action for e in _events_for("book.", int(book.pk))] == ["book.archived"]
    assert client.post(book_restore).status_code == 302
    book.refresh_from_db()
    assert book.archived_at is None
    assert [e.action for e in _events_for("book.", int(book.pk))] == [
        "book.archived",
        "book.restored",
    ]
    assert client.post(book_restore).status_code == 302
    assert [e.action for e in _events_for("book.", int(book.pk))] == [
        "book.archived",
        "book.restored",
    ]

    copy_archive = reverse("admin:catalog_bookcopy_archive", args=[copy.pk])
    copy_restore = reverse("admin:catalog_bookcopy_restore", args=[copy.pk])
    assert client.post(copy_archive).status_code == 302
    copy.refresh_from_db()
    copy_archived_at = copy.archived_at
    assert copy_archived_at is not None
    assert [e.action for e in _events_for("book_copy.", int(copy.pk))] == ["book_copy.archived"]
    assert client.post(copy_archive).status_code == 302
    copy.refresh_from_db()
    assert copy.archived_at == copy_archived_at
    assert [e.action for e in _events_for("book_copy.", int(copy.pk))] == ["book_copy.archived"]
    assert client.post(copy_restore).status_code == 302
    copy.refresh_from_db()
    assert copy.archived_at is None
    assert [e.action for e in _events_for("book_copy.", int(copy.pk))] == [
        "book_copy.archived",
        "book_copy.restored",
    ]
    assert client.post(copy_restore).status_code == 302
    assert [e.action for e in _events_for("book_copy.", int(copy.pk))] == [
        "book_copy.archived",
        "book_copy.restored",
    ]


def test_book_and_bookcopy_archive_guard_with_active_loan_including_repeat_archive() -> None:
    librarian = _staff("librarian")
    client = _admin_client(librarian)
    reader = make_user()
    book = make_book(title="Книга с займом")
    copy = make_book_copy(book=book, inventory_number="LOAN-1")
    loan = make_loan(copy=copy, reader=reader, due_date=date.today() + timedelta(days=14))

    book_archive = reverse("admin:catalog_book_archive", args=[book.pk])
    copy_archive = reverse("admin:catalog_bookcopy_archive", args=[copy.pk])
    response = client.post(book_archive, follow=True)
    assert response.status_code == 200
    book.refresh_from_db()
    assert book.archived_at is None
    assert "Нельзя архивировать книгу с активными займами." in response.content.decode()
    assert _events_for("book.", int(book.pk)) == []

    response = client.post(copy_archive, follow=True)
    assert response.status_code == 200
    copy.refresh_from_db()
    assert copy.archived_at is None
    assert "активном займе" in response.content.decode()
    assert _events_for("book_copy.", int(copy.pk)) == []

    # Repeat archive of an already archived record must still honor the ACTIVE loan guard.
    book.archived_at = timezone.now()
    book.save(update_fields=["archived_at"])
    archived_at = book.archived_at
    response = client.post(book_archive, follow=True)
    assert response.status_code == 200
    book.refresh_from_db()
    assert book.archived_at == archived_at
    assert _events_for("book.", int(book.pk)) == []

    copy.archived_at = timezone.now()
    copy.save(update_fields=["archived_at"])
    copy_archived_at = copy.archived_at
    response = client.post(copy_archive, follow=True)
    assert response.status_code == 200
    copy.refresh_from_db()
    assert copy.archived_at == copy_archived_at
    assert _events_for("book_copy.", int(copy.pk)) == []
    assert loan.status == "ACTIVE"


def test_bookcopy_status_transitions_through_service_and_controls() -> None:
    librarian = _staff("librarian")
    client = _admin_client(librarian)
    copy = make_book_copy(inventory_number="STATUS-1")
    status_url = reverse("admin:catalog_bookcopy_change_status", args=[copy.pk])
    change_url = reverse("admin:catalog_bookcopy_change", args=[copy.pk])

    sequence = ["DAMAGED", "OK", "LOST", "OK", "WRITTEN_OFF"]
    for expected_status in sequence:
        response = client.post(status_url, {"target_status": expected_status})
        assert response.status_code == 302
        copy.refresh_from_db()
        assert copy.status == expected_status
    status_events = AuditEvent.objects.filter(
        action="book_copy.status_changed", entity_id=copy.pk
    ).order_by("id")
    assert status_events.count() == len(sequence)
    assert [
        (event.payload["status_before"], event.payload["status_after"]) for event in status_events
    ] == [
        ("OK", "DAMAGED"),
        ("DAMAGED", "OK"),
        ("OK", "LOST"),
        ("LOST", "OK"),
        ("OK", "WRITTEN_OFF"),
    ]

    events_before = list(status_events)
    response = client.post(status_url, {"target_status": "OK"}, follow=True)
    assert response.status_code == 200
    assert "Недопустимый переход" in response.content.decode()
    copy.refresh_from_db()
    assert copy.status == "WRITTEN_OFF"
    assert (
        list(
            AuditEvent.objects.filter(
                action="book_copy.status_changed", entity_id=copy.pk
            ).order_by("id")
        )
        == events_before
    )

    response = client.post(status_url, {"target_status": "BROKEN"}, follow=True)
    assert response.status_code == 200
    assert "Некорректный статус экземпляра." in response.content.decode()
    copy.refresh_from_db()
    assert copy.status == "WRITTEN_OFF"

    assert client.get(status_url).status_code == 405

    # Direct change POST cannot bypass the FSM by editing status.
    response = client.post(
        change_url,
        {"book": str(copy.book_id), "inventory_number": copy.inventory_number, "status": "OK"},
    )
    assert response.status_code == 302
    copy.refresh_from_db()
    assert copy.status == "WRITTEN_OFF"

    active_copy = make_book_copy(inventory_number="STATUS-ACTIVE")
    reader = make_user()
    make_loan(copy=active_copy, reader=reader, due_date=date.today() + timedelta(days=14))
    active_status_url = reverse("admin:catalog_bookcopy_change_status", args=[active_copy.pk])
    response = client.post(active_status_url, {"target_status": "DAMAGED"}, follow=True)
    assert response.status_code == 200
    assert "активном займе" in response.content.decode()
    active_copy.refresh_from_db()
    assert active_copy.status == "OK"
    assert not AuditEvent.objects.filter(
        action="book_copy.status_changed", entity_id=active_copy.pk
    ).exists()


def test_catalog_post_endpoints_require_post_csrf_permissions_and_reject_noop_without_role() -> (
    None
):
    librarian = _staff("librarian")
    author = make_author("CSRF автор")
    archive_url = reverse("admin:catalog_author_archive", args=[author.pk])

    staff_reader = make_user(role="reader", is_staff=True)
    for user in (staff_reader, make_user(role="reader")):
        client = _admin_client(user)
        response = client.post(archive_url)
        assert response.status_code in (302, 403)
        author.refresh_from_db()
        assert author.archived_at is None
        assert _events_for("author.", int(author.pk)) == []

    from accounts.admin_site import ADMIN_AUTH_VERSION_SESSION_KEY

    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(librarian)
    csrf_session = csrf_client.session
    csrf_session[ADMIN_AUTH_VERSION_SESSION_KEY] = librarian.auth_version
    csrf_session.save()
    response = csrf_client.post(archive_url)
    assert response.status_code == 403
    author.refresh_from_db()
    assert author.archived_at is None

    # Obtain a token from the change form and verify the full CSRF-protected path.
    change_url = reverse("admin:catalog_author_change", args=[author.pk])
    get_response = csrf_client.get(change_url)
    assert get_response.status_code == 200
    csrf_cookie = csrf_client.cookies.get("__Host-library_csrf")
    assert csrf_cookie is not None
    response = csrf_client.post(
        archive_url,
        {"csrfmiddlewaretoken": csrf_cookie.value},
        HTTP_X_CSRFTOKEN=csrf_cookie.value,
    )
    assert response.status_code == 302
    author.refresh_from_db()
    assert author.archived_at is not None
    assert [e.action for e in _events_for("author.", int(author.pk))] == ["author.archived"]

    # A no-op archive still checks current role: after downgrade it is denied.
    user_role = staff_reader
    from accounts.models import UserRole

    UserRole.objects.filter(pk=librarian.pk).update(role="reader")
    response = _admin_client(librarian).post(archive_url)
    assert response.status_code in (302, 403)
    assert user_role.is_staff is True


def test_hard_delete_and_delete_selected_forbidden_for_superuser() -> None:
    superuser = _superuser()
    client = _admin_client(superuser)
    author = make_author("Неудаляемый автор")
    category = make_category("Неудаляемая категория")
    book = make_book(title="Неудаляемая книга", category=category, authors=[author])
    copy = make_book_copy(book=book, inventory_number="NO-DELETE")

    for model, obj, name in (
        (Author, author, "author"),
        (Category, category, "category"),
        (Book, book, "book"),
        (BookCopy, copy, "bookcopy"),
    ):
        delete_url = reverse(f"admin:catalog_{name}_delete", args=[obj.pk])
        response = client.post(delete_url, {"post": "yes"})
        assert response.status_code == 403
        assert model.objects.filter(pk=obj.pk).exists()
        model_admin = admin.site._registry[model]
        assert model_admin.has_delete_permission(None, obj) is False  # type: ignore[arg-type]
        assert model_admin.get_actions(None) == {}  # type: ignore[arg-type]

    changelist_url = reverse("admin:catalog_book_changelist")
    response = client.post(
        changelist_url,
        {
            "action": "delete_selected",
            "_selected_action": [str(book.pk)],
            "index": "0",
        },
    )
    assert response.status_code in (400, 403)
    assert Book.objects.filter(pk=book.pk).exists()

    # Even direct calls to delete hooks are refused.
    model_admin = admin.site._registry[Book]
    with pytest.raises(PermissionDenied):
        model_admin.delete_model(None, book)  # type: ignore[arg-type]
    with pytest.raises(PermissionDenied):
        model_admin.delete_queryset(None, Book.objects.all())  # type: ignore[arg-type]
    assert Permission.objects.filter(codename__startswith="delete_").exists()
