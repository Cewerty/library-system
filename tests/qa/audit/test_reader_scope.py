from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.admin_site import ADMIN_AUTH_VERSION_SESSION_KEY
from accounts.models import User
from audit.contracts import format_audit_date, format_audit_datetime
from audit.models import AuditEvent
from audit.queries import audit_event, audit_events
from audit.recorder import DjangoAuditRecorder
from catalog.models import Book, BookCopy, Category
from circulation.models import Loan
from circulation.queries import own_loans
from tests.qa.accounts.helpers import configure_http_auth, fetch_csrf, secure_client
from tests.qa.fixtures.catalog import QaCatalog
from tests.qa.fixtures.clocks import CLUB_TZ
from tests.qa.fixtures.identities import SYNTHETIC_PASSWORD, QaIdentities

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def _copy(book: Book, status: str = BookCopy.Status.OK) -> BookCopy:
    return BookCopy.objects.create(
        book=book,
        inventory_number=f"QA-SCOPE-COPY-{uuid4().hex[:12]}",
        status=status,
    )


def _book(category: Category, title: str) -> Book:
    return Book.objects.create(title=title, category=category, isbn="")


def _direct_loan(
    reader: User,
    copy: BookCopy,
    *,
    issued_at: datetime,
    due_date: date,
    status: str = Loan.Status.ACTIVE,
    closed_at: datetime | None = None,
    cancellation_reason: str | None = None,
) -> Loan:
    return Loan.objects.create(
        reader=reader,
        copy=copy,
        issued_at=issued_at,
        due_date=due_date,
        status=status,
        closed_at=closed_at,
        cancellation_reason=cancellation_reason,
    )


def _record(
    actor: User,
    *,
    action: str,
    entity_type: str,
    entity_id: int,
    occurred_at: datetime,
    payload: Mapping[str, object],
) -> AuditEvent:
    return DjangoAuditRecorder().record(
        actor=actor,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        correlation_id=uuid4(),
        payload=payload,
        occurred_at=occurred_at,
    )


def _login_client(username: str) -> Client:
    client = secure_client()
    token = fetch_csrf(client, "/auth/login/")
    response = client.post(
        "/auth/login/",
        {
            "username": username,
            "password": SYNTHETIC_PASSWORD,
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert response.status_code == 302
    assert response["Location"] == "/account/"
    return client


def _staff_client(user: User) -> Client:
    client = Client()
    client.force_login(user)
    session = client.session
    session[ADMIN_AUTH_VERSION_SESSION_KEY] = user.auth_version
    session.save()
    return client


def _result_context(response: Any) -> Any:
    context = response.context
    assert context is not None
    return context["cl"]


def test_reader_cabinet_and_own_loans_show_only_own_all_statuses_without_audit_access(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    configure_http_auth(settings, monkeypatch)
    now = timezone.now()
    local_today = now.astimezone(CLUB_TZ).date()
    issued = now - timedelta(days=12)
    closed_at = issued + timedelta(days=1)
    reader = qa_identities.r1
    other = qa_identities.r2
    category = qa_catalog.category

    active_title = "QA_OWN_ACTIVE_TITLE"
    overdue_title = "QA_OWN_OVERDUE_TITLE"
    returned_title = "QA_OWN_RETURNED_TITLE"
    lost_title = "QA_OWN_LOST_TITLE"
    cancelled_title = "QA_OWN_CANCELLED_TITLE"
    other_title = "QA_OTHER_READER_SECRET_TITLE"

    active = _direct_loan(
        reader,
        _copy(_book(category, active_title)),
        issued_at=issued,
        due_date=local_today + timedelta(days=5),
        status=Loan.Status.ACTIVE,
    )
    overdue = _direct_loan(
        reader,
        _copy(_book(category, overdue_title)),
        issued_at=issued,
        due_date=local_today - timedelta(days=1),
        status=Loan.Status.ACTIVE,
    )
    returned = _direct_loan(
        reader,
        _copy(_book(category, returned_title)),
        issued_at=issued,
        due_date=local_today - timedelta(days=2),
        status=Loan.Status.RETURNED,
        closed_at=closed_at,
    )
    lost = _direct_loan(
        reader,
        _copy(_book(category, lost_title), BookCopy.Status.LOST),
        issued_at=issued,
        due_date=local_today - timedelta(days=3),
        status=Loan.Status.LOST,
        closed_at=closed_at,
    )
    cancelled = _direct_loan(
        reader,
        _copy(_book(category, cancelled_title)),
        issued_at=issued,
        due_date=local_today - timedelta(days=4),
        status=Loan.Status.CANCELLED,
        closed_at=closed_at,
        cancellation_reason="QA cancelled",
    )
    other_loan = _direct_loan(
        other,
        _copy(_book(category, other_title)),
        issued_at=issued,
        due_date=local_today + timedelta(days=5),
        status=Loan.Status.ACTIVE,
    )
    own_loans_created = (active, overdue, returned, lost, cancelled)
    hidden_event = _record(
        qa_identities.librarian,
        action="loan.issued",
        entity_type="loan",
        entity_id=int(other_loan.pk),
        occurred_at=now,
        payload={
            "reader_id": int(other.pk),
            "copy_id": int(other_loan.copy_id),
            "issued_at": format_audit_datetime(now),
            "due_date": format_audit_date(local_today + timedelta(days=5)),
        },
    )

    views = list(own_loans(int(reader.pk)))
    assert {view.loan_id for view in views} == {int(loan.pk) for loan in own_loans_created}
    assert {view.status for view in views} == {
        Loan.Status.ACTIVE,
        Loan.Status.RETURNED,
        Loan.Status.LOST,
        Loan.Status.CANCELLED,
    }
    assert int(other_loan.pk) not in {view.loan_id for view in views}
    by_id = {view.loan_id: view for view in views}
    assert by_id[int(active.pk)].is_overdue is False
    assert by_id[int(overdue.pk)].is_overdue is True
    for closed_loan in (returned, lost, cancelled):
        assert by_id[int(closed_loan.pk)].is_overdue is False

    own_titles = (
        active_title,
        overdue_title,
        returned_title,
        lost_title,
        cancelled_title,
    )
    client = _login_client(reader.username)
    response = client.get("/account/", secure=True)
    assert response.status_code == 200
    html = response.content.decode()
    for title in own_titles:
        assert title in html
    assert other_title not in html
    assert "loan.issued" not in html
    assert str(hidden_event.correlation_id) not in html

    tampered = client.get(
        f"/account/loans/?reader_id={int(other.pk)}&loan_id={int(other_loan.pk)}",
        secure=True,
    )
    assert tampered.status_code == 200
    tampered_html = tampered.content.decode()
    for title in own_titles:
        assert title in tampered_html
    assert other_title not in tampered_html

    partial = client.get("/account/loans/", secure=True, HTTP_HX_REQUEST="true")
    assert partial.status_code == 200
    partial_html = partial.content.decode()
    for title in own_titles:
        assert title in partial_html
    assert other_title not in partial_html
    assert "<html" not in partial_html.lower()

    foreign = client.get(f"/account/loans/{int(other_loan.pk)}/", secure=True)
    assert foreign.status_code == 404
    assert other_title not in foreign.content.decode()

    anonymous = Client().get("/account/", secure=True)
    assert anonymous.status_code == 302
    assert other_title not in anonymous.content.decode()

    for actor in (reader, other, qa_identities.no_role, qa_identities.m1):
        with pytest.raises(PermissionDenied):
            audit_events(actor)
        with pytest.raises(PermissionDenied):
            audit_event(actor, int(hidden_event.pk))

    reader_admin_client = _staff_client(reader)
    audit_url = reverse("admin:audit_auditevent_changelist")
    denied_response = reader_admin_client.get(audit_url)
    assert denied_response.status_code in (302, 403)
    assert str(hidden_event.correlation_id) not in denied_response.content.decode()


def test_audit_read_scope_masks_accounts_events_from_librarian_and_allows_admin(
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    librarian = qa_identities.librarian
    admin = qa_identities.admin
    reader = qa_identities.r1
    other_reader = qa_identities.r2
    base_time = datetime(2026, 12, 17, 10, 0, tzinfo=CLUB_TZ)

    author_event = _record(
        librarian,
        action="author.created",
        entity_type="author",
        entity_id=11,
        occurred_at=base_time - timedelta(hours=2),
        payload={"changed_fields": ["name"]},
    )
    book_event = _record(
        librarian,
        action="book.created",
        entity_type="book",
        entity_id=12,
        occurred_at=base_time - timedelta(hours=1),
        payload={"changed_fields": ["title"]},
    )
    loan_event = _record(
        librarian,
        action="loan.issued",
        entity_type="loan",
        entity_id=13,
        occurred_at=base_time,
        payload={
            "reader_id": int(reader.pk),
            "copy_id": int(qa_catalog.copies.ok.pk),
            "issued_at": format_audit_datetime(base_time),
            "due_date": format_audit_date(date(2026, 12, 31)),
        },
    )
    hidden_registration = _record(
        reader,
        action="user.registered",
        entity_type="user",
        entity_id=int(reader.pk),
        occurred_at=base_time + timedelta(hours=1),
        payload={},
    )
    hidden_roles = _record(
        admin,
        action="user.roles_changed",
        entity_type="user",
        entity_id=int(other_reader.pk),
        occurred_at=base_time + timedelta(hours=2),
        payload={"roles_before": ["reader"], "roles_after": ["librarian"]},
    )
    forged_in_author_scope = _record(
        admin,
        action="user.registered",
        entity_type="author",
        entity_id=99,
        occurred_at=base_time + timedelta(hours=3),
        payload={},
    )
    allowed_ids = {int(author_event.pk), int(book_event.pk), int(loan_event.pk)}
    hidden_events = (hidden_registration, hidden_roles, forged_in_author_scope)

    librarian_events = list(audit_events(librarian))
    assert [int(event.pk) for event in librarian_events] == [
        int(loan_event.pk),
        int(book_event.pk),
        int(author_event.pk),
    ]
    assert {int(event.pk) for event in librarian_events} == allowed_ids
    for hidden in hidden_events:
        assert int(hidden.pk) not in allowed_ids
        assert int(hidden.pk) not in {int(event.pk) for event in librarian_events}

    assert not audit_events(librarian, entity_type="user").exists()
    assert not audit_events(librarian, action="user.registered").exists()
    assert not audit_events(librarian, action="user.roles_changed").exists()
    assert not audit_events(librarian, entity_id=int(hidden_roles.entity_id)).exists()
    assert not audit_events(librarian, actor_id=int(admin.pk)).exists()
    filtered = audit_events(
        librarian,
        action="author.created",
        entity_type="author",
        entity_id=11,
    )
    assert list(filtered) == [author_event]

    admin_events = list(audit_events(admin))
    assert [int(event.pk) for event in admin_events] == [
        int(forged_in_author_scope.pk),
        int(hidden_roles.pk),
        int(hidden_registration.pk),
        int(loan_event.pk),
        int(book_event.pk),
        int(author_event.pk),
    ]
    assert {int(event.pk) for event in admin_events} == allowed_ids | {
        int(event.pk) for event in hidden_events
    }
    assert set(int(event.pk) for event in audit_events(admin, entity_type="user")) == {
        int(hidden_registration.pk),
        int(hidden_roles.pk),
    }
    assert set(int(event.pk) for event in audit_events(admin, action="user.registered")) == {
        int(hidden_registration.pk),
        int(forged_in_author_scope.pk),
    }
    assert set(int(event.pk) for event in audit_events(admin, actor_id=int(admin.pk))) == {
        int(hidden_roles.pk),
        int(forged_in_author_scope.pk),
    }

    assert audit_event(librarian, int(author_event.pk)) == author_event
    for hidden in hidden_events:
        with pytest.raises(AuditEvent.DoesNotExist):
            audit_event(librarian, int(hidden.pk))
        assert audit_event(admin, int(hidden.pk)) == hidden

    for denied_actor in (
        reader,
        other_reader,
        qa_identities.no_role,
        qa_identities.m1,
    ):
        with pytest.raises(PermissionDenied):
            audit_events(denied_actor)
        with pytest.raises(PermissionDenied):
            audit_event(denied_actor, int(author_event.pk))


def test_audit_admin_scope_idor_filters_and_occurred_id_pagination_boundaries(
    qa_identities: QaIdentities,
) -> None:
    AuditEvent.objects.all().delete()
    librarian = qa_identities.librarian
    admin = qa_identities.admin
    reader = qa_identities.r1
    same_time = datetime(2026, 12, 17, 10, 0, tzinfo=CLUB_TZ)

    allowed_events = [
        _record(
            librarian,
            action="author.created",
            entity_type="author",
            entity_id=1000 + index,
            occurred_at=same_time,
            payload={"changed_fields": ["name"]},
        )
        for index in range(25)
    ]
    hidden_newer = [
        _record(
            admin,
            action="user.roles_changed",
            entity_type="user",
            entity_id=2000 + index,
            occurred_at=same_time + timedelta(hours=1),
            payload={"roles_before": ["reader"], "roles_after": ["admin"]},
        )
        for index in range(3)
    ]
    hidden_same_time = [
        _record(
            admin,
            action="user.registered",
            entity_type="user",
            entity_id=int(reader.pk),
            occurred_at=same_time,
            payload={},
        )
        for _ in range(2)
    ]
    hidden_events = [*hidden_newer, *hidden_same_time]
    allowed_ids_desc = sorted([int(event.pk) for event in allowed_events], reverse=True)
    changelist_url = reverse("admin:audit_auditevent_changelist")
    client = _staff_client(librarian)

    page_one = client.get(changelist_url)
    assert page_one.status_code == 200
    cl1 = _result_context(page_one)
    assert cl1.result_count == 25
    assert len(cl1.result_list) == 20
    assert [int(obj.pk) for obj in cl1.result_list] == allowed_ids_desc[:20]
    page_one_html = page_one.content.decode()
    for hidden in hidden_events:
        assert str(hidden.correlation_id) not in page_one_html
    assert "user.roles_changed" not in page_one_html
    assert "user.registered" not in page_one_html

    page_two = client.get(changelist_url, {"p": "2"})
    assert page_two.status_code == 200
    cl2 = _result_context(page_two)
    assert cl2.result_count == 25
    assert len(cl2.result_list) == 5
    assert [int(obj.pk) for obj in cl2.result_list] == allowed_ids_desc[20:]
    page_two_html = page_two.content.decode()
    for hidden in hidden_events:
        assert str(hidden.correlation_id) not in page_two_html
    page_one_ids = {int(obj.pk) for obj in cl1.result_list}
    page_two_ids = {int(obj.pk) for obj in cl2.result_list}
    assert page_one_ids.isdisjoint(page_two_ids)
    assert page_one_ids | page_two_ids == set(allowed_ids_desc)

    for params in (
        {"entity_type": "user"},
        {"action": "user.roles_changed"},
        {"action": "user.registered"},
        {"entity_id": str(int(hidden_newer[0].entity_id))},
        {"actor_id": str(int(admin.pk))},
        {"entity_id": "not-an-int"},
        {"actor_id": "-1"},
    ):
        response = client.get(changelist_url, params)
        assert response.status_code == 200, params
        result_cl = _result_context(response)
        assert result_cl.result_count == 0, params
        assert not result_cl.result_list, params
        body = response.content.decode()
        for hidden in hidden_events:
            assert str(hidden.correlation_id) not in body, params

    combined_filtered = client.get(
        changelist_url,
        {"entity_type": "author", "action": "author.created", "p": "2"},
    )
    assert combined_filtered.status_code == 200
    combined_cl = _result_context(combined_filtered)
    assert combined_cl.result_count == 25
    assert [int(obj.pk) for obj in combined_cl.result_list] == allowed_ids_desc[20:]

    allowed_detail_url = reverse(
        "admin:audit_auditevent_change",
        args=[int(allowed_events[0].pk)],
    )
    allowed_detail = client.get(allowed_detail_url)
    assert allowed_detail.status_code == 200
    assert "author.created" in allowed_detail.content.decode()

    hidden_detail_url = reverse(
        "admin:audit_auditevent_change",
        args=[int(hidden_newer[0].pk)],
    )
    hidden_detail = client.get(hidden_detail_url)
    assert hidden_detail.status_code != 200
    assert "user.roles_changed" not in hidden_detail.content.decode()
    hidden_followed = client.get(hidden_detail_url, follow=True)
    assert "user.roles_changed" not in hidden_followed.content.decode()

    admin_client = _staff_client(admin)
    admin_list = admin_client.get(changelist_url)
    assert admin_list.status_code == 200
    admin_cl = _result_context(admin_list)
    assert admin_cl.result_count == 30
    assert len(admin_cl.result_list) == 20
    assert "user.roles_changed" in admin_list.content.decode()
    admin_users = admin_client.get(changelist_url, {"entity_type": "user"})
    assert admin_users.status_code == 200
    assert _result_context(admin_users).result_count == 5
    admin_hidden_detail = admin_client.get(hidden_detail_url)
    assert admin_hidden_detail.status_code == 200
    assert "user.roles_changed" in admin_hidden_detail.content.decode()

    for denied_client in (
        _staff_client(reader),
        _staff_client(qa_identities.m1),
        Client(),
    ):
        denied_list = denied_client.get(changelist_url)
        assert denied_list.status_code in (302, 403)
        denied_body = denied_list.content.decode()
        assert "author.created" not in denied_body
        assert str(allowed_events[0].correlation_id) not in denied_body
        denied_detail = denied_client.get(allowed_detail_url)
        assert denied_detail.status_code in (302, 403)
        assert "author.created" not in denied_detail.content.decode()
