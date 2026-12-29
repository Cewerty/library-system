from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

import pytest
from django.contrib import admin
from django.test import Client
from django.urls import reverse
from unfold.admin import ModelAdmin as UnfoldModelAdmin  # pyright: ignore[reportMissingTypeStubs]

from accounts.models import User, UserRole
from accounts.services import DjangoUserAccessService
from audit.contracts import format_audit_date, format_audit_datetime
from audit.models import AuditEvent
from audit.recorder import DjangoAuditRecorder
from tests.factories import make_user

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


def _client_for(user: User) -> Client:
    from accounts.admin_site import ADMIN_AUTH_VERSION_SESSION_KEY

    client = Client()
    client.force_login(user)
    session = client.session
    session[ADMIN_AUTH_VERSION_SESSION_KEY] = user.auth_version
    session.save()
    return client


def _event(
    actor: User,
    *,
    action: str,
    entity_type: str,
    entity_id: int,
    occurred_at: datetime,
    payload: dict[str, object] | None = None,
) -> AuditEvent:
    if payload is None:
        payload = {"changed_fields": ["name"]}
    return DjangoAuditRecorder().record(
        actor=actor,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        correlation_id=uuid4(),
        occurred_at=occurred_at,
        payload=payload,
    )


def _loan_event(actor: User, *, occurred_at: datetime, reader_id: int) -> AuditEvent:
    return _event(
        actor,
        action="loan.issued",
        entity_type="loan",
        entity_id=999,
        occurred_at=occurred_at,
        payload={
            "reader_id": reader_id,
            "copy_id": 1,
            "issued_at": format_audit_datetime(occurred_at),
            "due_date": format_audit_date(date(2026, 12, 31)),
        },
    )


def _result_context(response: Any) -> Any:
    context = response.context
    assert context is not None
    return context["cl"]


def test_audit_event_admin_is_on_unfold_site_and_scope_separates_roles() -> None:
    assert AuditEvent in admin.site._registry
    assert isinstance(admin.site._registry[AuditEvent], UnfoldModelAdmin)
    librarian = _staff("librarian")
    administrator = _staff("admin")
    reader = make_user(role="reader")
    staff_reader = make_user(role="reader", is_staff=True)
    reader_for_loan = make_user(role="reader")
    AuditEvent.objects.all().delete()

    base_time = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
    author_event = _event(
        librarian,
        action="author.created",
        entity_type="author",
        entity_id=11,
        occurred_at=base_time,
    )
    book_event = _event(
        librarian,
        action="book.created",
        entity_type="book",
        entity_id=12,
        occurred_at=base_time,
    )
    loan_event = _loan_event(librarian, occurred_at=base_time, reader_id=int(reader_for_loan.pk))
    hidden_user_event = _event(
        administrator,
        action="user.roles_changed",
        entity_type="user",
        entity_id=int(reader.pk),
        occurred_at=base_time,
        payload={"roles_before": ["reader"], "roles_after": ["librarian"]},
    )
    hidden_registration = _event(
        reader,
        action="user.registered",
        entity_type="user",
        entity_id=int(reader.pk),
        occurred_at=base_time,
        payload={},
    )

    changelist_url = reverse("admin:audit_auditevent_changelist")
    librarian_client = _client_for(librarian)
    response = librarian_client.get(changelist_url)
    assert response.status_code == 200
    html = response.content.decode()
    assert "author.created" in html
    assert "book.created" in html
    assert "loan.issued" in html
    assert "user.roles_changed" not in html
    assert "user.registered" not in html
    assert str(author_event.correlation_id) in html
    assert str(book_event.correlation_id) in html
    assert str(loan_event.correlation_id) in html
    assert str(hidden_user_event.correlation_id) not in html
    assert str(hidden_registration.correlation_id) not in html
    cl = _result_context(response)
    assert cl.result_count == 3
    assert {obj.pk for obj in cl.result_list} == {
        author_event.pk,
        book_event.pk,
        loan_event.pk,
    }

    admin_client = _client_for(administrator)
    response = admin_client.get(changelist_url)
    assert response.status_code == 200
    admin_html = response.content.decode()
    assert "user.roles_changed" in admin_html
    assert "user.registered" in admin_html
    assert _result_context(response).result_count == 5

    detail_url = reverse("admin:audit_auditevent_change", args=[author_event.pk])
    response = librarian_client.get(detail_url)
    assert response.status_code == 200
    assert "author.created" in response.content.decode()
    hidden_url = reverse("admin:audit_auditevent_change", args=[hidden_user_event.pk])
    response = librarian_client.get(hidden_url)
    assert response.status_code != 200
    assert "user.roles_changed" not in response.content.decode()
    response = librarian_client.get(hidden_url, follow=True)
    assert "user.roles_changed" not in response.content.decode()
    response = admin_client.get(hidden_url)
    assert response.status_code == 200
    assert "user.roles_changed" in response.content.decode()

    for user in (reader, staff_reader):
        denied_client = _client_for(user)
        response = denied_client.get(changelist_url)
        assert response.status_code in (302, 403)
        assert "author.created" not in response.content.decode()
        detail_response = denied_client.get(detail_url)
        assert detail_response.status_code in (302, 403)
        assert "author.created" not in detail_response.content.decode()
    anonymous = Client()
    response = anonymous.get(changelist_url)
    assert response.status_code == 302
    assert "author.created" not in response.content.decode()


def test_audit_filters_tampering_and_counts_stay_inside_scope() -> None:
    librarian = _staff("librarian")
    administrator = _staff("admin")
    hidden_actor = make_user(role="admin")
    AuditEvent.objects.all().delete()
    base_time = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
    allowed = _event(
        librarian,
        action="book.created",
        entity_type="book",
        entity_id=42,
        occurred_at=base_time,
    )
    _event(
        librarian,
        action="author.created",
        entity_type="author",
        entity_id=43,
        occurred_at=base_time,
    )
    hidden = _event(
        hidden_actor,
        action="user.roles_changed",
        entity_type="user",
        entity_id=int(librarian.pk),
        occurred_at=base_time,
        payload={"roles_before": ["reader"], "roles_after": ["librarian"]},
    )
    changelist_url = reverse("admin:audit_auditevent_changelist")
    client = _client_for(librarian)

    response = client.get(changelist_url, {"entity_type": "user"})
    assert response.status_code == 200
    assert _result_context(response).result_count == 0
    assert str(hidden.correlation_id) not in response.content.decode()

    response = client.get(changelist_url, {"action": "user.roles_changed"})
    assert response.status_code == 200
    assert _result_context(response).result_count == 0
    assert str(hidden.correlation_id) not in response.content.decode()

    response = client.get(changelist_url, {"entity_id": str(hidden.entity_id)})
    assert response.status_code == 200
    assert _result_context(response).result_count == 0
    assert str(hidden.correlation_id) not in response.content.decode()

    response = client.get(changelist_url, {"actor_id": str(hidden_actor.pk)})
    assert response.status_code == 200
    assert _result_context(response).result_count == 0
    assert str(hidden.correlation_id) not in response.content.decode()

    response = client.get(changelist_url, {"entity_id": "not-an-id"})
    assert response.status_code == 200
    assert _result_context(response).result_count == 0
    response = client.get(changelist_url, {"actor_id": "-5"})
    assert response.status_code == 200
    assert _result_context(response).result_count == 0

    response = client.get(
        changelist_url,
        {"entity_type": "book", "entity_id": "42", "action": "book.created"},
    )
    assert response.status_code == 200
    cl = _result_context(response)
    assert cl.result_count == 1
    assert [obj.pk for obj in cl.result_list] == [allowed.pk]

    admin_response = _client_for(administrator).get(changelist_url, {"entity_type": "user"})
    assert admin_response.status_code == 200
    admin_cl = _result_context(admin_response)
    assert admin_cl.result_count == 1
    assert [obj.pk for obj in admin_cl.result_list] == [hidden.pk]
    assert hidden.entity_type == "user"


def test_audit_same_timestamps_ordering_pagination_and_scope() -> None:
    librarian = _staff("librarian")
    administrator = _staff("admin")
    AuditEvent.objects.all().delete()
    same_time = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
    allowed_events = [
        _event(
            librarian,
            action="author.created",
            entity_type="author",
            entity_id=1000 + index,
            occurred_at=same_time,
        )
        for index in range(25)
    ]
    # Newer hidden events must not appear in librarian pages or counts.
    hidden_events = [
        _event(
            administrator,
            action="user.roles_changed",
            entity_type="user",
            entity_id=2000 + index,
            occurred_at=datetime(2026, 12, 17, 11, 0, tzinfo=UTC),
            payload={"roles_before": ["reader"], "roles_after": ["admin"]},
        )
        for index in range(3)
    ]
    changelist_url = reverse("admin:audit_auditevent_changelist")
    client = _client_for(librarian)

    page_one = client.get(changelist_url)
    assert page_one.status_code == 200
    cl1 = _result_context(page_one)
    assert cl1.result_count == 25
    assert len(cl1.result_list) == 20
    expected_page_one = sorted([int(event.pk) for event in allowed_events], reverse=True)[:20]
    assert [int(event.pk) for event in cl1.result_list] == expected_page_one
    page_one_html = page_one.content.decode()
    for hidden in hidden_events:
        assert str(hidden.correlation_id) not in page_one_html
        assert "user.roles_changed" not in page_one_html

    page_two = client.get(changelist_url, {"p": "2"})
    assert page_two.status_code == 200
    cl2 = _result_context(page_two)
    assert cl2.result_count == 25
    assert len(cl2.result_list) == 5
    expected_page_two = sorted([int(event.pk) for event in allowed_events], reverse=True)[20:]
    assert [int(event.pk) for event in cl2.result_list] == expected_page_two
    page_two_html = page_two.content.decode()
    for hidden in hidden_events:
        assert str(hidden.correlation_id) not in page_two_html
        assert "user.roles_changed" not in page_two_html

    # Filters apply inside the scoped page/total as well.
    filtered_page = client.get(changelist_url, {"entity_type": "author", "p": "2"})
    assert filtered_page.status_code == 200
    filtered_cl = _result_context(filtered_page)
    assert filtered_cl.result_count == 25
    assert [int(event.pk) for event in filtered_cl.result_list] == expected_page_two


def test_audit_admin_mutations_blocked_for_superuser_and_other_staff() -> None:
    librarian = _staff("librarian")
    administrator = _staff("admin")
    superuser = _superuser()
    AuditEvent.objects.all().delete()
    event = _event(
        administrator,
        action="book.created",
        entity_type="book",
        entity_id=7,
        occurred_at=datetime(2026, 12, 17, 10, 0, tzinfo=UTC),
    )
    event_before = _event(
        administrator,
        action="author.created",
        entity_type="author",
        entity_id=8,
        occurred_at=datetime(2026, 12, 17, 10, 1, tzinfo=UTC),
    )
    changelist_url = reverse("admin:audit_auditevent_changelist")
    add_url = reverse("admin:audit_auditevent_add")
    change_url = reverse("admin:audit_auditevent_change", args=[event.pk])
    delete_url = reverse("admin:audit_auditevent_delete", args=[event.pk])
    model_admin = admin.site._registry[AuditEvent]
    assert model_admin.has_add_permission(None) is False  # type: ignore[arg-type]
    assert model_admin.has_change_permission(None) is False  # type: ignore[arg-type]
    assert model_admin.has_delete_permission(None) is False  # type: ignore[arg-type]
    assert model_admin.list_editable == ()
    assert model_admin.get_inline_instances(None) == []  # type: ignore[arg-type]

    for user in (librarian, administrator, superuser):
        client = _client_for(user)
        response = client.get(changelist_url)
        assert response.status_code == 200
        html = response.content.decode()
        assert "delete_selected" not in html
        assert "action-select" not in html

        assert client.get(add_url).status_code == 403
        assert (
            client.post(
                add_url,
                {
                    "action": "user.registered",
                    "entity_type": "user",
                    "entity_id": "1",
                    "correlation_id": str(uuid4()),
                    "payload": "{}",
                },
            ).status_code
            == 403
        )

        assert (
            client.post(
                change_url,
                {
                    "occurred_at_0": "2026-12-17",
                    "occurred_at_1": "10:00:00",
                    "action": "tampered.action",
                    "entity_type": "book",
                    "entity_id": str(event.entity_id),
                    "correlation_id": str(event.correlation_id),
                    "payload": '{"changed_fields": ["tampered"]}',
                },
            ).status_code
            == 403
        )
        assert client.post(delete_url, {"post": "yes"}).status_code == 403
        response = client.post(
            changelist_url,
            {
                "action": "delete_selected",
                "_selected_action": [str(event.pk)],
                "index": "0",
            },
        )
        assert response.status_code == 403
        event.refresh_from_db()
        assert event.action == "book.created"
        assert AuditEvent.objects.filter(pk=event.pk).exists()
        assert AuditEvent.objects.filter(pk=event_before.pk).exists()

    # Read-only detail is available to authorized roles and shows no save controls.
    response = _client_for(librarian).get(change_url)
    assert response.status_code == 200
    detail_html = response.content.decode()
    assert "book.created" in detail_html
    assert 'name="_save"' not in detail_html
    assert 'name="_continue"' not in detail_html
    assert event.action == "book.created"
    assert UserRole.objects.filter(user=superuser).get().role == "admin"
