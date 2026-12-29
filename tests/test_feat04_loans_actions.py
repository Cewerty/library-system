from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from django.test import Client
from django.utils import timezone

from accounts.models import User
from audit.contracts import format_audit_datetime
from audit.models import AuditEvent
from catalog.models import Book, BookCopy
from circulation.constants import CLUB_TZ
from circulation.models import Loan
from circulation.queries import available_count, default_due_date
from circulation.services import CirculationService
from tests.factories import make_book, make_book_copy, make_loan, make_user
from tests.feat04.loans_helpers import (
    issue_loan,
    login_client,
    make_admin_actor,
    make_librarian,
)

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def _setup() -> tuple[User, User, Client]:
    admin_actor = make_admin_actor()
    librarian = make_librarian(admin_actor)
    return admin_actor, librarian, login_client(librarian)


def test_mark_lost_flow_lists_and_does_not_block_new_loan() -> None:
    _admin_actor, librarian, client = _setup()
    reader = make_user(username="loans_lost_reader")
    copy = make_book_copy()
    loan = issue_loan(librarian, copy=copy, reader=reader)
    audit_before = AuditEvent.objects.count()

    confirm = client.get(f"/admin/circulation/loan/lost/{loan.pk}/", secure=True)
    assert confirm.status_code == 200
    assert "Подтвердить потерю" in confirm.content.decode()
    loan.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert AuditEvent.objects.count() == audit_before

    response = client.post(
        f"/admin/circulation/loan/lost/{loan.pk}/",
        secure=True,
        follow=True,
    )
    assert response.status_code == 200
    assert "утерян" in response.content.decode().lower()
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.LOST
    assert loan.closed_at is not None
    assert loan.closed_at >= loan.issued_at
    assert copy.status == BookCopy.Status.LOST
    assert available_count(int(copy.book_id)) == 0
    event = AuditEvent.objects.get(action="loan.lost")
    assert event.actor_id == librarian.pk
    assert event.entity_type == "loan"
    assert event.entity_id == loan.pk
    assert event.payload["copy_status_before"] == "OK"
    assert event.payload["copy_status_after"] == "LOST"
    assert AuditEvent.objects.count() == audit_before + 1

    active_html = client.get("/admin/circulation/loan/active/", secure=True).content.decode()
    overdue_html = client.get("/admin/circulation/loan/overdue/", secure=True).content.decode()
    assert f"№{loan.pk}" not in active_html
    assert f"№{loan.pk}" not in overdue_html

    second = client.post(f"/admin/circulation/loan/lost/{loan.pk}/", secure=True)
    assert second.status_code == 409
    loan.refresh_from_db()
    assert loan.status == Loan.Status.LOST
    assert AuditEvent.objects.count() == audit_before + 1

    # LOST loan does not block a new loan for the same reader on another copy.
    other_copy = make_book_copy()
    new_loan = issue_loan(librarian, copy=other_copy, reader=reader)
    assert new_loan.status == Loan.Status.ACTIVE
    assert new_loan.pk != loan.pk


def test_cancel_requires_reason_copy_stays_ok_and_available_audit_created() -> None:
    _admin_actor, librarian, client = _setup()
    reader = make_user(username="loans_cancel_reader")
    book = make_book()
    copy = make_book_copy(book=book)
    loan = issue_loan(librarian, copy=copy, reader=reader)
    assert available_count(int(book.pk)) == 0
    issued_event = AuditEvent.objects.get(action="loan.issued")
    issued_payload = issued_event.payload
    audit_before = AuditEvent.objects.count()

    page = client.get(f"/admin/circulation/loan/cancel/{loan.pk}/", secure=True)
    assert page.status_code == 200
    assert 'name="reason"' in page.content.decode()
    loan.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert AuditEvent.objects.count() == audit_before

    for bad_reason in ("", "   "):
        response = client.post(
            f"/admin/circulation/loan/cancel/{loan.pk}/",
            {"reason": bad_reason},
            secure=True,
        )
        assert response.status_code == 400
        body = response.content.decode()
        assert "Укажите причину" in body or "не может быть пустой" in body
        loan.refresh_from_db()
        assert loan.status == Loan.Status.ACTIVE
        assert loan.cancellation_reason is None
        assert AuditEvent.objects.count() == audit_before

    response = client.post(
        f"/admin/circulation/loan/cancel/{loan.pk}/",
        {"reason": "  Ошибочная выдача  "},
        secure=True,
        follow=True,
    )
    assert response.status_code == 200
    assert "отменена" in response.content.decode().lower()
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.CANCELLED
    assert loan.closed_at is not None
    assert loan.closed_at >= loan.issued_at
    assert loan.cancellation_reason == "Ошибочная выдача"
    assert copy.status == BookCopy.Status.OK
    assert available_count(int(book.pk)) == 1
    assert AuditEvent.objects.get(action="loan.cancelled").payload["reason"] == "Ошибочная выдача"
    assert AuditEvent.objects.get(pk=issued_event.pk).payload == issued_payload
    assert AuditEvent.objects.count() == audit_before + 1
    assert not Loan.objects.filter(reader=reader, status=Loan.Status.ACTIVE).exists()

    second = client.post(
        f"/admin/circulation/loan/cancel/{loan.pk}/",
        {"reason": "again"},
        secure=True,
    )
    assert second.status_code == 409
    assert AuditEvent.objects.count() == audit_before + 1

    # Cancellation is rejected for RETURNED and LOST loans as well.
    returned_loan = issue_loan(librarian, copy=make_book_copy(), reader=reader)
    CirculationService().return_loan(
        librarian,
        loan_id=int(returned_loan.pk),
        copy_status="OK",
        idempotency_key=uuid4(),
        correlation_id=uuid4(),
    )
    returned_cancel = client.post(
        f"/admin/circulation/loan/cancel/{returned_loan.pk}/",
        {"reason": "cannot"},
        secure=True,
    )
    assert returned_cancel.status_code == 409
    returned_loan.refresh_from_db()
    assert returned_loan.status == Loan.Status.RETURNED

    lost_loan = issue_loan(librarian, copy=make_book_copy(), reader=reader)
    CirculationService().mark_loan_lost(
        librarian, loan_id=int(lost_loan.pk), correlation_id=uuid4()
    )
    lost_cancel = client.post(
        f"/admin/circulation/loan/cancel/{lost_loan.pk}/",
        {"reason": "cannot"},
        secure=True,
    )
    assert lost_cancel.status_code == 409
    lost_loan.refresh_from_db()
    assert lost_loan.status == Loan.Status.LOST


def test_reverse_return_requires_reason_restores_active_and_ok_including_damaged() -> None:
    _admin_actor, librarian, client = _setup()
    reader = make_user(username="loans_reverse_reader")
    book = make_book()
    copy = make_book_copy(book=book)
    loan = issue_loan(librarian, copy=copy, reader=reader)
    result = CirculationService().return_loan(
        librarian,
        loan_id=int(loan.pk),
        copy_status="OK",
        idempotency_key=uuid4(),
        correlation_id=uuid4(),
    )
    return_event = AuditEvent.objects.get(action="loan.returned")
    return_payload = return_event.payload
    audit_before = AuditEvent.objects.count()

    page = client.get(f"/admin/circulation/loan/reverse-return/{loan.pk}/", secure=True)
    assert page.status_code == 200
    assert 'name="reason"' in page.content.decode()
    loan.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert AuditEvent.objects.count() == audit_before

    for bad_reason in ("", "   "):
        response = client.post(
            f"/admin/circulation/loan/reverse-return/{loan.pk}/",
            {"reason": bad_reason},
            secure=True,
        )
        assert response.status_code == 400
        loan.refresh_from_db()
        assert loan.status == Loan.Status.RETURNED
        assert AuditEvent.objects.count() == audit_before

    response = client.post(
        f"/admin/circulation/loan/reverse-return/{loan.pk}/",
        {"reason": "  Ошибочный возврат  "},
        secure=True,
        follow=True,
    )
    assert response.status_code == 200
    assert "компенсирован" in response.content.decode().lower()
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert loan.closed_at is None
    assert copy.status == BookCopy.Status.OK
    assert available_count(int(book.pk)) == 0  # copy is back on ACTIVE loan
    reversal = AuditEvent.objects.get(action="loan.return_reversal")
    assert reversal.entity_id == loan.pk
    assert reversal.payload["closed_at_before"] == format_audit_datetime(result.closed_at)
    assert reversal.payload["reason"] == "Ошибочный возврат"
    assert AuditEvent.objects.get(pk=return_event.pk).payload == return_payload
    assert AuditEvent.objects.count() == audit_before + 1

    # DAMAGED erroneous return is compensated to ACTIVE with copy forced to OK;
    # copy stays unavailable until a real return.
    damaged_copy = make_book_copy(book=make_book())
    damaged_loan = issue_loan(librarian, copy=damaged_copy, reader=reader)
    CirculationService().return_loan(
        librarian,
        loan_id=int(damaged_loan.pk),
        copy_status="DAMAGED",
        idempotency_key=uuid4(),
        correlation_id=uuid4(),
    )
    damaged_copy.refresh_from_db()
    assert damaged_copy.status == BookCopy.Status.DAMAGED
    damaged_return_payload = AuditEvent.objects.get(
        action="loan.returned", entity_id=damaged_loan.pk
    ).payload
    damaged_reverse = client.post(
        f"/admin/circulation/loan/reverse-return/{damaged_loan.pk}/",
        {"reason": "ошибочно принят повреждённым"},
        secure=True,
    )
    assert damaged_reverse.status_code == 302
    damaged_loan.refresh_from_db()
    damaged_copy.refresh_from_db()
    assert damaged_loan.status == Loan.Status.ACTIVE
    assert damaged_loan.closed_at is None
    assert damaged_copy.status == BookCopy.Status.OK
    assert available_count(int(damaged_copy.book_id)) == 0
    assert (
        AuditEvent.objects.get(action="loan.returned", entity_id=damaged_loan.pk).payload
        == damaged_return_payload
    )

    # After compensation the actual return works with a fresh idempotency key.
    actual_return = CirculationService().return_loan(
        librarian,
        loan_id=int(damaged_loan.pk),
        copy_status="OK",
        idempotency_key=uuid4(),
        correlation_id=uuid4(),
    )
    assert actual_return.replayed is False
    assert available_count(int(damaged_copy.book_id)) == 1

    # Non-RETURNED loans cannot be reversed.
    issued_past = timezone.now() - timedelta(hours=1)
    active_loan = make_loan(
        copy=make_book_copy(),
        reader=reader,
        issued_at=issued_past,
        due_date=default_due_date(),
        status=Loan.Status.ACTIVE,
    )
    cancelled_loan = make_loan(
        copy=make_book_copy(),
        reader=reader,
        issued_at=issued_past,
        due_date=default_due_date(),
        status=Loan.Status.CANCELLED,
        closed_at=timezone.now(),
        cancellation_reason="ошибка",
    )
    for fresh_loan in (active_loan, cancelled_loan):
        audit_mark = AuditEvent.objects.count()
        conflict = client.post(
            f"/admin/circulation/loan/reverse-return/{fresh_loan.pk}/",
            {"reason": "нельзя"},
            secure=True,
        )
        assert conflict.status_code == 409
        expected_status = fresh_loan.status
        fresh_loan.refresh_from_db()
        assert fresh_loan.status == expected_status
        assert AuditEvent.objects.count() == audit_mark


def test_reverse_return_forbidden_after_reissue_archive_lost_written_off() -> None:
    _admin_actor, librarian, client = _setup()
    reader = make_user(username="loans_reverse_forbidden_reader")

    def returned_loan(*, book: Book | None = None) -> tuple[BookCopy, Loan]:
        copy = make_book_copy(book=book)
        loan = issue_loan(librarian, copy=copy, reader=reader)
        CirculationService().return_loan(
            librarian,
            loan_id=int(loan.pk),
            copy_status="OK",
            idempotency_key=uuid4(),
            correlation_id=uuid4(),
        )
        loan.refresh_from_db()
        return copy, loan

    # 1. Reissue of the same copy after the return blocks reversal.
    copy, loan = returned_loan()
    reissued = issue_loan(librarian, copy=copy, reader=reader)
    before = AuditEvent.objects.count()
    response = client.post(
        f"/admin/circulation/loan/reverse-return/{loan.pk}/",
        {"reason": "нельзя"},
        secure=True,
    )
    assert response.status_code == 409
    loan.refresh_from_db()
    reissued.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert reissued.status == Loan.Status.ACTIVE
    assert AuditEvent.objects.count() == before

    # 2. Archived copy blocks reversal.
    copy, loan = returned_loan()
    CirculationService().archive_book_copy(librarian, int(copy.pk), correlation_id=uuid4())
    before = AuditEvent.objects.count()
    response = client.post(
        f"/admin/circulation/loan/reverse-return/{loan.pk}/",
        {"reason": "нельзя"},
        secure=True,
    )
    assert response.status_code == 409
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert copy.archived_at is not None
    assert AuditEvent.objects.count() == before

    # 3. Archived book blocks reversal.
    book = make_book()
    copy, loan = returned_loan(book=book)
    CirculationService().archive_book(librarian, int(book.pk), correlation_id=uuid4())
    before = AuditEvent.objects.count()
    response = client.post(
        f"/admin/circulation/loan/reverse-return/{loan.pk}/",
        {"reason": "нельзя"},
        secure=True,
    )
    assert response.status_code == 409
    loan.refresh_from_db()
    book.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert book.archived_at is not None
    assert AuditEvent.objects.count() == before

    # 4. Copy in LOST or WRITTEN_OFF state blocks reversal.
    for target_status in (BookCopy.Status.LOST, BookCopy.Status.WRITTEN_OFF):
        copy, loan = returned_loan()
        CirculationService().transition_book_copy(
            librarian,
            int(copy.pk),
            target_status=target_status,
            correlation_id=uuid4(),
        )
        before = AuditEvent.objects.count()
        response = client.post(
            f"/admin/circulation/loan/reverse-return/{loan.pk}/",
            {"reason": "нельзя"},
            secure=True,
        )
        assert response.status_code == 409, target_status
        loan.refresh_from_db()
        copy.refresh_from_db()
        assert loan.status == Loan.Status.RETURNED
        assert copy.status == target_status
        assert AuditEvent.objects.count() == before

    # 5. Original LOST loan cannot be reversed.
    lost_loan = issue_loan(librarian, copy=make_book_copy(), reader=reader)
    CirculationService().mark_loan_lost(
        librarian, loan_id=int(lost_loan.pk), correlation_id=uuid4()
    )
    before = AuditEvent.objects.count()
    lost_response = client.post(
        f"/admin/circulation/loan/reverse-return/{lost_loan.pk}/",
        {"reason": "нельзя"},
        secure=True,
    )
    assert lost_response.status_code == 409
    lost_loan.refresh_from_db()
    assert lost_loan.status == Loan.Status.LOST
    assert AuditEvent.objects.count() == before


def test_reader_lookup_lists_boundaries_and_empty_states(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _admin_actor, _librarian, client = _setup()
    fixed = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: fixed)
    today = fixed.astimezone(CLUB_TZ).date()
    assert today == date(2026, 1, 10)
    yesterday = today - timedelta(days=1)

    # Empty states.
    active_empty = client.get("/admin/circulation/loan/active/", secure=True)
    assert active_empty.status_code == 200
    assert "Активных займов нет." in active_empty.content.decode()
    overdue_empty = client.get("/admin/circulation/loan/overdue/", secure=True)
    assert overdue_empty.status_code == 200
    assert "Просроченных займов нет." in overdue_empty.content.decode()

    # Reader lookup by username displays full name/faculty/group for in-person
    # verification and does not leak unrelated readers or document fields.
    make_user(
        username="loans_lookup_reader",
        first_name="Анна",
        last_name="Соколова",
        patronymic="Ивановна",
        faculty="Прикладная математика",
        group="ПМ-24-1",
    )
    other = make_user(
        username="loans_other_lookup_reader",
        first_name="Пётр",
        last_name="Петров",
        faculty="Другой факультет",
        group="ДР-99-9",
    )
    audit_before = AuditEvent.objects.count()
    lookups = client.get(
        "/admin/circulation/loan/reader-lookup/",
        {"username": "  LOANS_LOOKUP_READER "},
        secure=True,
    )
    assert lookups.status_code == 200
    html = lookups.content.decode()
    assert "Соколова Анна Ивановна" in html
    assert "Прикладная математика" in html
    assert "ПМ-24-1" in html
    assert other.last_name not in html
    assert other.faculty not in html
    for forbidden in ("passport", "document_number", "document_scan", "document_photo"):
        assert f'name="{forbidden}"' not in html.lower()
    assert AuditEvent.objects.count() == audit_before

    unknown = client.get(
        "/admin/circulation/loan/reader-lookup/",
        {"username": "no_such_reader_xyz"},
        secure=True,
    )
    assert unknown.status_code == 200
    assert "не найден" in unknown.content.decode()
    assert AuditEvent.objects.count() == audit_before

    # Lists: due today is not overdue, due yesterday is overdue; completed
    # loans stay out of both lists.
    issued_at = fixed - timedelta(days=5)
    active_today_reader = make_user(username="loans_due_today_reader")
    active_overdue_reader = make_user(username="loans_due_yesterday_reader")
    returned_reader = make_user(username="loans_list_returned_reader")
    lost_reader = make_user(username="loans_list_lost_reader")
    cancelled_reader = make_user(username="loans_list_cancelled_reader")
    loan_today = make_loan(
        copy=make_book_copy(),
        reader=active_today_reader,
        issued_at=issued_at,
        due_date=today,
        status=Loan.Status.ACTIVE,
    )
    loan_overdue = make_loan(
        copy=make_book_copy(),
        reader=active_overdue_reader,
        issued_at=issued_at,
        due_date=yesterday,
        status=Loan.Status.ACTIVE,
    )
    closed_at = fixed - timedelta(hours=1)
    make_loan(
        copy=make_book_copy(),
        reader=returned_reader,
        issued_at=issued_at,
        due_date=yesterday,
        status=Loan.Status.RETURNED,
        closed_at=closed_at,
    )
    make_loan(
        copy=make_book_copy(),
        reader=lost_reader,
        issued_at=issued_at,
        due_date=yesterday,
        status=Loan.Status.LOST,
        closed_at=closed_at,
    )
    make_loan(
        copy=make_book_copy(),
        reader=cancelled_reader,
        issued_at=issued_at,
        due_date=yesterday,
        status=Loan.Status.CANCELLED,
        closed_at=closed_at,
        cancellation_reason="ошибка",
    )

    active_page = client.get("/admin/circulation/loan/active/", secure=True)
    assert active_page.status_code == 200
    active_html = active_page.content.decode()
    assert "Активных займов нет." not in active_html
    assert active_today_reader.username in active_html
    assert active_overdue_reader.username in active_html
    assert returned_reader.username not in active_html
    assert lost_reader.username not in active_html
    assert cancelled_reader.username not in active_html
    assert f"№{loan_today.pk}" in active_html
    assert f"№{loan_overdue.pk}" in active_html
    assert "<caption>" in active_html
    assert 'scope="col"' in active_html
    assert f"/admin/circulation/loan/return/{loan_overdue.pk}/" in active_html

    overdue_page = client.get("/admin/circulation/loan/overdue/", secure=True)
    assert overdue_page.status_code == 200
    overdue_html = overdue_page.content.decode()
    assert "Просроченных займов нет." not in overdue_html
    assert active_overdue_reader.username in overdue_html
    assert active_today_reader.username not in overdue_html
    assert returned_reader.username not in overdue_html
    assert f"№{loan_overdue.pk}" in overdue_html
    assert f"№{loan_today.pk}" not in overdue_html
    assert AuditEvent.objects.count() == audit_before
