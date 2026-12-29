from __future__ import annotations

from typing import Any

import pytest
from django.contrib.auth.hashers import Argon2PasswordHasher, identify_hasher

from accounts.models import User, UserRole
from accounts.services import register_user
from audit.models import AuditEvent
from tests.qa.accounts.helpers import (
    QA_REGISTRATION_PASSWORD,
    QA_STRONG_PASSWORD,
    QaFailingAuditRecorder,
    configure_http_auth,
    make_qa_user,
    registration_data,
    secure_client,
)

pytestmark = pytest.mark.integration


@pytest.mark.django_db
def test_self_registration_without_email_patronymic_is_atomic_and_audited(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_http_auth(settings, monkeypatch)
    client = secure_client()
    response = client.post(
        "/auth/register/",
        registration_data(
            username="qa_self_reader",
            password=QA_REGISTRATION_PASSWORD,
            confirm_password=QA_REGISTRATION_PASSWORD,
        ),
        secure=True,
    )
    assert response.status_code == 302
    assert response["Location"] == "/auth/login/"

    created = User.objects.get(username="qa_self_reader")
    assert created.email == ""
    assert created.patronymic == ""
    assert created.is_active is True
    assert created.is_staff is False
    assert created.is_superuser is False
    assert created.groups.count() == 0
    assert created.user_permissions.count() == 0
    assert created.check_password(QA_REGISTRATION_PASSWORD)
    assert not created.check_password("wrong-password-value")
    assert "argon2id" in created.password
    assert isinstance(identify_hasher(created.password), Argon2PasswordHasher)

    role = UserRole.objects.get(user=created)
    assert role.role == UserRole.Role.READER
    assert UserRole.objects.filter(user=created).count() == 1

    events = list(AuditEvent.objects.filter(action="user.registered"))
    assert len(events) == 1
    event = events[0]
    assert event.actor is not None
    assert event.actor_id is not None
    assert event.actor_id == created.pk
    assert event.entity_type == "user"
    assert event.entity_id == created.pk
    assert event.payload == {}
    assert AuditEvent.objects.count() == 1
    assert User.objects.count() == 1
    assert UserRole.objects.count() == 1

    # A recorder failure inside the registration transaction rolls all three writes back.
    before_users = User.objects.count()
    before_roles = UserRole.objects.count()
    before_events = AuditEvent.objects.count()
    failing = QaFailingAuditRecorder()
    with pytest.raises(RuntimeError):
        register_user(
            username="qa_rollback_reader",
            first_name="Rollback",
            last_name="Reader",
            faculty="Engineering",
            group="QA-24-1",
            password=QA_STRONG_PASSWORD,
            recorder=failing,
        )
    assert failing.calls == 1
    assert User.objects.count() == before_users
    assert UserRole.objects.count() == before_roles
    assert AuditEvent.objects.count() == before_events
    assert not User.objects.filter(username="qa_rollback_reader").exists()


@pytest.mark.django_db
def test_registration_ignores_spoofed_staff_role_and_permission_fields(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_http_auth(settings, monkeypatch)
    client = secure_client()
    response = client.post(
        "/auth/register/",
        {
            **registration_data(
                username="qa_spoof_reader",
                password=QA_REGISTRATION_PASSWORD,
                confirm_password=QA_REGISTRATION_PASSWORD,
            ),
            "is_staff": "true",
            "is_superuser": "true",
            "role": "admin",
            "role_name": "admin",
            "groups": "Administrators",
            "user_permissions": "audit.delete_auditevent",
            "permissions": "all",
        },
        secure=True,
    )
    assert response.status_code == 302

    user = User.objects.get(username="qa_spoof_reader")
    assert user.is_staff is False
    assert user.is_superuser is False
    assert user.is_active is True
    assert user.groups.count() == 0
    assert user.user_permissions.count() == 0
    assert user.has_perm("audit.delete_auditevent") is False
    assert UserRole.objects.get(user=user).role == UserRole.Role.READER
    event = AuditEvent.objects.get(action="user.registered")
    assert event.actor_id == user.pk
    assert event.payload == {}


@pytest.mark.django_db
def test_duplicate_username_case_and_trim_rejected_and_mismatch_preserves_safe_fields(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_http_auth(settings, monkeypatch)
    existing = make_qa_user(username="Qa_Duplicate_User")
    assert existing.pk is not None
    users_before = User.objects.count()
    roles_before = UserRole.objects.count()
    events_before = AuditEvent.objects.count()
    client = secure_client()

    for candidate in (
        "qa_duplicate_user",
        "  QA_DUPLICATE_USER  ",
        " Qa_Duplicate_User ",
    ):
        response = client.post(
            "/auth/register/",
            registration_data(username=candidate),
            secure=True,
        )
        assert response.status_code == 200
        html = response.content.decode()
        assert QA_REGISTRATION_PASSWORD not in html
        assert User.objects.count() == users_before
        assert UserRole.objects.count() == roles_before
        assert AuditEvent.objects.count() == events_before
        assert User.objects.filter(username__iexact=candidate.strip()).count() == 1, candidate

    mismatch = client.post(
        "/auth/register/",
        registration_data(
            username="qa_mismatch_keep",
            first_name="KeepFirst",
            last_name="KeepLast",
            faculty="KeepFaculty",
            group="KEEP-MISMATCH",
            password=QA_STRONG_PASSWORD,
            confirm_password=f"{QA_STRONG_PASSWORD}-different",
        ),
        secure=True,
    )
    assert mismatch.status_code == 200
    html = mismatch.content.decode()
    for safe_value in (
        "qa_mismatch_keep",
        "KeepFirst",
        "KeepLast",
        "KeepFaculty",
        "KEEP-MISMATCH",
    ):
        assert safe_value in html
    assert QA_STRONG_PASSWORD not in html
    assert f"{QA_STRONG_PASSWORD}-different" not in html
    assert not User.objects.filter(username="qa_mismatch_keep").exists()
    assert User.objects.count() == users_before
    assert UserRole.objects.count() == roles_before
    assert AuditEvent.objects.count() == events_before
