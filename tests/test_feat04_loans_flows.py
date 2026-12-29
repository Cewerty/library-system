from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from django.test import Client
from django.utils import timezone

from accounts.models import User
from audit.contracts import format_audit_date
from audit.models import AuditEvent
from catalog.models import BookCopy
from circulation.constants import CLUB_TZ
from circulation.models import Loan, ReturnIdempotencyRecord
from circulation.queries import available_count, default_due_date
from tests.factories import make_book, make_book_copy, make_loan, make_user
from tests.feat04.loans_helpers import (
    extract_idempotency_key,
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


def test_issue_default_due_date_plus_14_club_days_and_editable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _admin_actor, librarian, client = _setup()
    fixed = datetime(2026, 1, 1, 18, 59, 59, tzinfo=UTC)  # 2026-01-01 23:59:59 club time
    monkeypatch.setattr(timezone, "now", lambda: fixed)
    assert default_due_date() == date(2026, 1, 15)

    book = make_book()
    copy1 = make_book_copy(book=book)
    copy2 = make_book_copy(book=book)
    reader = make_user(username="loans_issue_reader")
    assert available_count(int(book.pk)) == 2

    page = client.get("/admin/circulation/loan/issue/", secure=True)
    assert page.status_code == 200
    html = page.content.decode()
    assert 'value="2026-01-15"' in html
    assert 'type="date"' in html
    assert "Выдача займа" in html
    assert 'name="reader_username"' in html
    assert 'name="copy"' in html
    assert 'name="due_date"' in html
    # No document number/scan/photo inputs are requested.
    lowered = html.lower()
    for forbidden in ("passport", "document_number", "document_scan", "document_photo"):
        assert f'name="{forbidden}"' not in lowered

    # Staff can edit the planned due date before submitting.
    response = client.post(
        "/admin/circulation/loan/issue/",
        {
            "reader_username": "  LOANS_ISSUE_READER  ",
            "copy": copy1.pk,
            "due_date": "2026-01-10",
        },
        secure=True,
        follow=True,
    )
    assert response.status_code == 200
    assert "Заём" in response.content.decode()
    loan = Loan.objects.get()
    assert loan.reader_id == reader.pk
    assert loan.copy_id == copy1.pk
    assert loan.status == Loan.Status.ACTIVE
    assert loan.due_date == date(2026, 1, 10)
    assert loan.issued_at == fixed
    assert available_count(int(book.pk)) == 1

    event = AuditEvent.objects.get(action="loan.issued")
    assert event.actor_id == librarian.pk
    assert event.entity_type == "loan"
    assert event.entity_id == loan.pk
    assert event.payload["due_date"] == format_audit_date(date(2026, 1, 10))

    # Default (+14) date also works when submitted unchanged.
    second = client.post(
        "/admin/circulation/loan/issue/",
        {
            "reader_username": reader.username,
            "copy": copy2.pk,
            "due_date": "2026-01-15",
        },
        secure=True,
    )
    assert second.status_code == 302
    second_loan = Loan.objects.exclude(pk=loan.pk).get()
    assert second_loan.due_date == date(2026, 1, 15)
    assert available_count(int(book.pk)) == 0


def test_issue_rejects_unavailable_archived_and_already_on_loan() -> None:
    _admin_actor, _librarian, client = _setup()
    reader = make_user(username="loans_unavailable_reader")
    other_reader = make_user(username="loans_other_unavailable_reader")
    audit_before = AuditEvent.objects.count()

    damaged = make_book_copy(status=BookCopy.Status.DAMAGED)
    written_off = make_book_copy(status=BookCopy.Status.WRITTEN_OFF)
    lost = make_book_copy(status=BookCopy.Status.LOST)
    archived_copy = make_book_copy(archived_at=timezone.now())
    archived_book = make_book(title="Архивная книга")
    archived_book.archived_at = timezone.now()
    archived_book.save(update_fields=["archived_at"])
    copy_in_archived_book = make_book_copy(book=archived_book)
    busy_copy = make_book_copy()
    make_loan(copy=busy_copy, reader=other_reader)

    for label, copy in (
        ("damaged", damaged),
        ("written_off", written_off),
        ("lost", lost),
        ("archived_copy", archived_copy),
        ("archived_book", copy_in_archived_book),
        ("busy_copy", busy_copy),
    ):
        response = client.post(
            "/admin/circulation/loan/issue/",
            {
                "reader_username": reader.username,
                "copy": copy.pk,
                "due_date": "2099-01-01",
            },
            secure=True,
        )
        assert response.status_code == 400, label
        assert "недоступен" in response.content.decode().lower()
        assert Loan.objects.filter(reader=reader).count() == 0, label
        assert AuditEvent.objects.count() == audit_before, label


def test_issue_rejects_deactivated_reader_and_overdue_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _admin_actor, _librarian, client = _setup()
    fixed = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: fixed)
    today = datetime(2026, 1, 10, 12, 0, tzinfo=UTC).astimezone(CLUB_TZ).date()
    assert today == date(2026, 1, 10)
    audit_before = AuditEvent.objects.count()

    # Deactivated reader cannot receive a new loan even if copy is available.
    inactive = make_user(username="loans_inactive_reader", is_active=False)
    copy_for_inactive = make_book_copy()
    inactive_response = client.post(
        "/admin/circulation/loan/issue/",
        {
            "reader_username": inactive.username,
            "copy": copy_for_inactive.pk,
            "due_date": str(today),
        },
        secure=True,
    )
    assert inactive_response.status_code == 409
    assert "деактивирован" in inactive_response.content.decode()
    assert Loan.objects.filter(reader=inactive).count() == 0

    past_issued = fixed - timedelta(days=3)
    yesterday = today - timedelta(days=1)

    # ACTIVE overdue loan (due_date yesterday) blocks a new issue.
    overdue_reader = make_user(username="loans_overdue_reader")
    make_loan(
        copy=make_book_copy(),
        reader=overdue_reader,
        issued_at=past_issued,
        due_date=yesterday,
        status=Loan.Status.ACTIVE,
    )
    copy_overdue = make_book_copy()
    overdue_response = client.post(
        "/admin/circulation/loan/issue/",
        {
            "reader_username": overdue_reader.username,
            "copy": copy_overdue.pk,
            "due_date": str(today + timedelta(days=14)),
        },
        secure=True,
    )
    assert overdue_response.status_code == 409
    assert "просрочен" in overdue_response.content.decode()
    assert Loan.objects.filter(reader=overdue_reader).count() == 1

    # due_date == today (club date) is NOT overdue and does not block.
    boundary_reader = make_user(username="loans_boundary_reader")
    make_loan(
        copy=make_book_copy(),
        reader=boundary_reader,
        issued_at=fixed - timedelta(hours=1),
        due_date=today,
        status=Loan.Status.ACTIVE,
    )
    copy_boundary = make_book_copy()
    boundary_issued = client.post(
        "/admin/circulation/loan/issue/",
        {
            "reader_username": boundary_reader.username,
            "copy": copy_boundary.pk,
            "due_date": str(today + timedelta(days=14)),
        },
        secure=True,
    )
    assert boundary_issued.status_code == 302
    assert Loan.objects.filter(reader=boundary_reader, status=Loan.Status.ACTIVE).count() == 2

    # RETURNED / LOST / CANCELLED overdue-dated loans do not block new issues.
    completed_reader = make_user(username="loans_completed_reader")
    closed_at = fixed - timedelta(hours=1)
    make_loan(
        copy=make_book_copy(),
        reader=completed_reader,
        issued_at=past_issued,
        due_date=yesterday,
        status=Loan.Status.RETURNED,
        closed_at=closed_at,
    )
    make_loan(
        copy=make_book_copy(),
        reader=completed_reader,
        issued_at=past_issued,
        due_date=yesterday,
        status=Loan.Status.LOST,
        closed_at=closed_at,
    )
    make_loan(
        copy=make_book_copy(),
        reader=completed_reader,
        issued_at=past_issued,
        due_date=yesterday,
        status=Loan.Status.CANCELLED,
        closed_at=closed_at,
        cancellation_reason="ошибка",
    )
    copy_completed = make_book_copy()
    completed_issued = client.post(
        "/admin/circulation/loan/issue/",
        {
            "reader_username": completed_reader.username,
            "copy": copy_completed.pk,
            "due_date": str(today),
        },
        secure=True,
    )
    assert completed_issued.status_code == 302
    assert Loan.objects.filter(reader=completed_reader, status=Loan.Status.ACTIVE).count() == 1

    # due_date earlier than the club's current date is rejected.
    fresh_reader = make_user(username="loans_past_due_reader")
    copy_past = make_book_copy()
    past_due = client.post(
        "/admin/circulation/loan/issue/",
        {
            "reader_username": fresh_reader.username,
            "copy": copy_past.pk,
            "due_date": str(yesterday),
        },
        secure=True,
    )
    assert past_due.status_code == 400
    assert Loan.objects.filter(reader=fresh_reader).count() == 0
    # Only the two successful issues in this test created audit events.
    assert AuditEvent.objects.count() == audit_before + 2
    copy_for_inactive.refresh_from_db()
    assert copy_for_inactive.status == BookCopy.Status.OK


def test_issue_multiple_active_loans_allowed_for_same_reader() -> None:
    _admin_actor, librarian, client = _setup()
    reader = make_user(username="loans_multi_reader")
    copy1 = make_book_copy()
    copy2 = make_book_copy()
    issue_loan(librarian, copy=copy1, reader=reader)
    response = client.post(
        "/admin/circulation/loan/issue/",
        {
            "reader_username": reader.username,
            "copy": copy2.pk,
            "due_date": str(default_due_date()),
        },
        secure=True,
    )
    assert response.status_code == 302
    assert Loan.objects.filter(reader=reader, status=Loan.Status.ACTIVE).count() == 2


def test_return_ok_and_damaged_availability_and_audit() -> None:
    _admin_actor, librarian, client = _setup()
    reader = make_user(username="loans_return_reader")

    # OK flow: availability 2 -> 1 -> 2.
    book = make_book()
    copy1 = make_book_copy(book=book)
    make_book_copy(book=book)
    assert available_count(int(book.pk)) == 2
    issue = client.post(
        "/admin/circulation/loan/issue/",
        {
            "reader_username": reader.username,
            "copy": copy1.pk,
            "due_date": str(default_due_date()),
        },
        secure=True,
    )
    assert issue.status_code == 302
    loan = Loan.objects.get(copy=copy1)
    assert available_count(int(book.pk)) == 1
    return_page = client.get(f"/admin/circulation/loan/return/{loan.pk}/", secure=True)
    assert return_page.status_code == 200
    key = extract_idempotency_key(return_page.content.decode())
    returned = client.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {"copy_status": "OK", "idempotency_key": key},
        secure=True,
        follow=True,
    )
    assert returned.status_code == 200
    assert "Возврат займа" in returned.content.decode()
    loan.refresh_from_db()
    copy1.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert loan.closed_at is not None
    assert copy1.status == BookCopy.Status.OK
    assert available_count(int(book.pk)) == 2
    event = AuditEvent.objects.get(action="loan.returned")
    assert event.actor_id == librarian.pk
    assert event.entity_id == loan.pk
    assert event.payload["copy_status_after"] == "OK"
    assert AuditEvent.objects.filter(action="loan.issued").count() == 1

    # DAMAGED flow: copy becomes unavailable and stays DAMAGED.
    damaged_book = make_book()
    damaged_copy = make_book_copy(book=damaged_book)
    damaged_loan = issue_loan(librarian, copy=damaged_copy, reader=reader)
    assert available_count(int(damaged_book.pk)) == 0
    damaged_key = extract_idempotency_key(
        client.get(
            f"/admin/circulation/loan/return/{damaged_loan.pk}/", secure=True
        ).content.decode()
    )
    damaged_response = client.post(
        f"/admin/circulation/loan/return/{damaged_loan.pk}/",
        {"copy_status": "DAMAGED", "idempotency_key": damaged_key},
        secure=True,
    )
    assert damaged_response.status_code == 302
    damaged_loan.refresh_from_db()
    damaged_copy.refresh_from_db()
    assert damaged_loan.status == Loan.Status.RETURNED
    assert damaged_loan.closed_at is not None
    assert damaged_copy.status == BookCopy.Status.DAMAGED
    assert available_count(int(damaged_book.pk)) == 0
    damaged_event = AuditEvent.objects.get(action="loan.returned", entity_id=damaged_loan.pk)
    assert damaged_event.payload["copy_status_after"] == "DAMAGED"


def test_return_rejects_unknown_status_and_invalid_key_before_mutation() -> None:
    _admin_actor, librarian, client = _setup()
    reader = make_user(username="loans_bad_return_reader")
    loan = issue_loan(librarian, copy=make_book_copy(), reader=reader)
    audit_before = AuditEvent.objects.count()
    page = client.get(f"/admin/circulation/loan/return/{loan.pk}/", secure=True)
    key = extract_idempotency_key(page.content.decode())

    bad_status = client.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {"copy_status": "LOST", "idempotency_key": key},
        secure=True,
    )
    assert bad_status.status_code == 400
    assert "OK" in bad_status.content.decode() and "DAMAGED" in bad_status.content.decode()
    assert key in bad_status.content.decode()
    loan.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert AuditEvent.objects.count() == audit_before

    missing_key = client.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {"copy_status": "OK"},
        secure=True,
    )
    assert missing_key.status_code == 400
    loan.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert AuditEvent.objects.count() == audit_before
    assert ReturnIdempotencyRecord.objects.count() == 0


def test_return_idempotency_replay_conflict_and_after_compensation() -> None:
    _admin_actor, librarian, client = _setup()
    reader = make_user(username="loans_idem_reader")
    copy = make_book_copy()
    loan = issue_loan(librarian, copy=copy, reader=reader)
    other_loan = issue_loan(librarian, copy=make_book_copy(), reader=reader)

    first_page = client.get(f"/admin/circulation/loan/return/{loan.pk}/", secure=True)
    key = extract_idempotency_key(first_page.content.decode())
    second_page = client.get(f"/admin/circulation/loan/return/{loan.pk}/", secure=True)
    other_key = extract_idempotency_key(second_page.content.decode())
    assert UUID(key)
    assert UUID(other_key)
    assert key != other_key
    audit_before = AuditEvent.objects.count()

    first = client.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {"copy_status": "OK", "idempotency_key": key},
        secure=True,
    )
    assert first.status_code == 302
    loan.refresh_from_db()
    original_closed_at = loan.closed_at
    assert loan.status == Loan.Status.RETURNED
    assert original_closed_at is not None
    assert ReturnIdempotencyRecord.objects.filter(actor=librarian, key=key).count() == 1
    return_audit = AuditEvent.objects.get(action="loan.returned", entity_id=loan.pk)
    audit_after_first = AuditEvent.objects.count()
    assert audit_after_first == audit_before + 1
    copy.refresh_from_db()
    assert copy.status == BookCopy.Status.OK

    # Sequential replay of the exact same request returns saved success without
    # mutation or a second audit event.
    replay = client.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {"copy_status": "OK", "idempotency_key": key},
        secure=True,
        follow=True,
    )
    assert replay.status_code == 200
    assert "Повтор возврата" in replay.content.decode()
    loan.refresh_from_db()
    assert loan.closed_at == original_closed_at
    assert ReturnIdempotencyRecord.objects.count() == 1
    assert AuditEvent.objects.count() == audit_after_first
    assert AuditEvent.objects.get(pk=return_audit.pk).payload == return_audit.payload

    # Same key with different parameters is a controlled conflict.
    conflict_status = client.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {"copy_status": "DAMAGED", "idempotency_key": key},
        secure=True,
    )
    assert conflict_status.status_code == 409
    assert "Ключ идемпотентности" in conflict_status.content.decode()
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert copy.status == BookCopy.Status.OK
    assert AuditEvent.objects.count() == audit_after_first

    conflict_loan = client.post(
        f"/admin/circulation/loan/return/{other_loan.pk}/",
        {"copy_status": "OK", "idempotency_key": key},
        secure=True,
    )
    assert conflict_loan.status_code == 409
    other_loan.refresh_from_db()
    assert other_loan.status == Loan.Status.ACTIVE
    assert AuditEvent.objects.count() == audit_after_first

    # A new key cannot return an already RETURNED loan again.
    new_key_conflict = client.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {"copy_status": "OK", "idempotency_key": str(uuid4())},
        secure=True,
    )
    assert new_key_conflict.status_code == 409
    loan.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert loan.closed_at == original_closed_at
    assert AuditEvent.objects.count() == audit_after_first

    # Compensate the return; replay of the original key still returns original
    # result and does not re-close the ACTIVE loan.
    reversed_response = client.post(
        f"/admin/circulation/loan/reverse-return/{loan.pk}/",
        {"reason": "ошибочный возврат"},
        secure=True,
    )
    assert reversed_response.status_code == 302
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert loan.closed_at is None
    assert copy.status == BookCopy.Status.OK
    audit_after_reverse = AuditEvent.objects.count()
    assert audit_after_reverse == audit_after_first + 1

    replay_after_compensation = client.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {"copy_status": "OK", "idempotency_key": key},
        secure=True,
        follow=True,
    )
    assert replay_after_compensation.status_code == 200
    assert "Повтор возврата" in replay_after_compensation.content.decode()
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert loan.closed_at is None
    assert copy.status == BookCopy.Status.OK
    assert AuditEvent.objects.count() == audit_after_reverse
    assert ReturnIdempotencyRecord.objects.count() == 1
    assert AuditEvent.objects.get(action="loan.returned").payload == return_audit.payload

    # Sanity: other loan was never mutated by conflict attempts.
    other_loan.refresh_from_db()
    assert other_loan.status == Loan.Status.ACTIVE


def test_return_form_reuses_hidden_key_after_form_error_then_succeeds() -> None:
    _admin_actor, librarian, client = _setup()
    reader = make_user(username="loans_key_retry_reader")
    loan = issue_loan(librarian, copy=make_book_copy(), reader=reader)
    page = client.get(f"/admin/circulation/loan/return/{loan.pk}/", secure=True)
    key = extract_idempotency_key(page.content.decode())
    bad = client.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {"copy_status": "BROKEN", "idempotency_key": key},
        secure=True,
    )
    assert bad.status_code == 400
    assert key in bad.content.decode()
    loan.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    good = client.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {"copy_status": "OK", "idempotency_key": key},
        secure=True,
    )
    assert good.status_code == 302
    loan.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert ReturnIdempotencyRecord.objects.filter(actor=librarian, key=key).count() == 1
