# ruff: noqa: RUF001
from __future__ import annotations

import re
from typing import Any
from uuid import uuid4

import pytest
from django.contrib import admin
from django.test import Client

from audit.models import AuditEvent
from catalog.contracts import CatalogValidationError
from catalog.models import Author, Book, BookCopy, Category
from catalog.services import LocalCatalogService
from circulation.services import CirculationService
from tests.qa.fixtures.catalog import QaCatalog
from tests.qa.fixtures.identities import QaIdentities

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def test_archive_restore_round_trip_for_all_references_and_book_copy_preserves_links(
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    actor = qa_identities.librarian
    catalog_service = LocalCatalogService()
    circulation_service = CirculationService()
    author = qa_catalog.author
    category = qa_catalog.category
    book = qa_catalog.book_for_copies
    copy = qa_catalog.copies.ok

    assert book.authors.filter(pk=author.pk).exists()
    assert int(book.category_id) == int(category.pk)
    assert int(copy.book_id) == int(book.pk)

    author_archive_cid = uuid4()
    archived_author = catalog_service.archive_author(
        actor,
        int(author.pk),
        correlation_id=author_archive_cid,
    )
    assert archived_author.archived_at is not None
    assert Author.objects.filter(pk=author.pk).exists()
    assert book.authors.filter(pk=author.pk).exists()
    assert (
        AuditEvent.objects.filter(
            correlation_id=author_archive_cid,
            action="author.archived",
        ).count()
        == 1
    )
    restored_author = catalog_service.restore_author(actor, int(author.pk), correlation_id=uuid4())
    assert restored_author.archived_at is None
    assert book.authors.filter(pk=author.pk).exists()

    category_archive_cid = uuid4()
    archived_category = catalog_service.archive_category(
        actor,
        int(category.pk),
        correlation_id=category_archive_cid,
    )
    assert archived_category.archived_at is not None
    book.refresh_from_db()
    assert int(book.category_id) == int(category.pk)
    assert Category.objects.filter(pk=category.pk).exists()
    assert (
        AuditEvent.objects.filter(
            correlation_id=category_archive_cid,
            action="category.archived",
        ).count()
        == 1
    )
    restored_category = catalog_service.restore_category(
        actor,
        int(category.pk),
        correlation_id=uuid4(),
    )
    assert restored_category.archived_at is None
    assert Category.objects.filter(pk=category.pk).exists()
    book.refresh_from_db()
    assert int(book.category_id) == int(category.pk)

    copy_archive_cid = uuid4()
    circulation_service.archive_book_copy(
        actor,
        int(copy.pk),
        correlation_id=copy_archive_cid,
    )
    copy.refresh_from_db()
    assert copy.archived_at is not None
    assert int(copy.book_id) == int(book.pk)
    assert BookCopy.objects.filter(pk=copy.pk).exists()
    assert (
        AuditEvent.objects.filter(
            correlation_id=copy_archive_cid,
            action="book_copy.archived",
        ).count()
        == 1
    )
    circulation_service.restore_book_copy(
        actor,
        int(copy.pk),
        correlation_id=uuid4(),
    )
    copy.refresh_from_db()
    assert copy.archived_at is None
    assert int(copy.book_id) == int(book.pk)

    book_archive_cid = uuid4()
    circulation_service.archive_book(actor, int(book.pk), correlation_id=book_archive_cid)
    book.refresh_from_db()
    assert book.archived_at is not None
    assert Book.objects.filter(pk=book.pk).exists()
    assert BookCopy.objects.filter(pk=copy.pk, book_id=book.pk).exists()
    assert (
        AuditEvent.objects.filter(
            correlation_id=book_archive_cid,
            action="book.archived",
        ).count()
        == 1
    )
    circulation_service.restore_book(actor, int(book.pk), correlation_id=uuid4())
    book.refresh_from_db()
    assert book.archived_at is None
    assert int(copy.book_id) == int(book.pk)
    assert book.authors.filter(pk=author.pk).exists()
    assert int(book.category_id) == int(category.pk)


def test_q4_archived_links_render_as_text_but_hidden_from_filters_and_new_bindings_rejected(
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    archived_author = qa_catalog.by_code["AA"]
    archived_category = qa_catalog.by_code["KA"]
    assert isinstance(archived_author, Author)
    assert isinstance(archived_category, Category)
    book = qa_catalog.book_with_archived_links
    active_author = qa_catalog.author
    active_category = qa_catalog.category

    client = Client()
    list_response = client.get("/catalog/")
    assert list_response.status_code == 200
    list_html = list_response.content.decode()
    assert book.title in list_html
    assert archived_author.name in list_html
    assert archived_category.name in list_html

    select_match = re.search(r'<select id="catalog-category".*?</select>', list_html, re.DOTALL)
    assert select_match is not None
    select_html = select_match.group(0)
    assert active_category.name in select_html
    assert archived_category.name not in select_html

    detail = client.get(f"/catalog/{book.pk}/")
    assert detail.status_code == 200
    detail_html = detail.content.decode()
    assert archived_author.name in detail_html
    assert archived_category.name in detail_html

    # When the FEAT-04 Admin book form is registered on the admin site, its
    # create/edit selectors must also hide AA/KA while keeping existing links
    # selectable on the edit form. On the FEAT-02 baseline this UI is absent.
    book_admin: Any = getattr(admin.site, "_registry", {}).get(Book)
    if book_admin is not None:
        form_class: Any = book_admin.form
        add_form: Any = form_class()
        add_category_ids = set(add_form.fields["category"].queryset.values_list("id", flat=True))
        add_author_ids = set(add_form.fields["authors"].queryset.values_list("id", flat=True))
        assert int(archived_category.pk) not in add_category_ids
        assert int(archived_author.pk) not in add_author_ids
        assert int(active_category.pk) in add_category_ids
        assert int(active_author.pk) in add_author_ids

        edit_form: Any = form_class(instance=book)
        edit_category_ids = set(edit_form.fields["category"].queryset.values_list("id", flat=True))
        edit_author_ids = set(edit_form.fields["authors"].queryset.values_list("id", flat=True))
        assert int(archived_category.pk) in edit_category_ids
        assert int(archived_author.pk) in edit_author_ids

    service = LocalCatalogService()
    actor = qa_identities.librarian
    books_before = Book.objects.count()
    with pytest.raises(CatalogValidationError):
        service.create_book(
            actor,
            title="Новая книга с архивной категорией",
            category_id=int(archived_category.pk),
            author_ids=[int(active_author.pk)],
            correlation_id=uuid4(),
        )
    with pytest.raises(CatalogValidationError):
        service.create_book(
            actor,
            title="Новая книга с архивным автором",
            category_id=int(active_category.pk),
            author_ids=[int(archived_author.pk)],
            correlation_id=uuid4(),
        )
    assert Book.objects.count() == books_before

    active_book = qa_catalog.book_without_authors
    with pytest.raises(CatalogValidationError):
        service.update_book(
            actor,
            int(active_book.pk),
            title=active_book.title,
            category_id=int(archived_category.pk),
            author_ids=[],
            correlation_id=uuid4(),
        )
    with pytest.raises(CatalogValidationError):
        service.update_book(
            actor,
            int(active_book.pk),
            title=active_book.title,
            category_id=int(active_category.pk),
            author_ids=[int(archived_author.pk)],
            correlation_id=uuid4(),
        )
    active_book.refresh_from_db()
    assert int(active_book.category_id) == int(active_category.pk)
    assert active_book.authors.count() == 0

    # Existing historical links to AA/KA remain valid while editing the book.
    preserved = service.update_book(
        actor,
        int(book.pk),
        title=book.title,
        category_id=int(archived_category.pk),
        author_ids=[int(archived_author.pk), int(active_author.pk)],
        correlation_id=uuid4(),
    )
    assert int(preserved.category_id) == int(archived_category.pk)
    assert set(preserved.authors.values_list("id", flat=True)) == {
        int(archived_author.pk),
        int(active_author.pk),
    }
