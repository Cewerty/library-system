from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from django.db import connection

from accounts.admin_site import ADMIN_AUTH_VERSION_SESSION_KEY
from accounts.errors import (
    AccessDeniedError,
    InvalidRecoveryCodeError,
    InvalidTokenError,
    PasswordPolicyError,
)
from accounts.models import RecoveryCode, RefreshSession, User, UserRole
from accounts.services import RECOVERY_CODE_TTL, issue_recovery_code, redeem_recovery_code
from accounts.tokens import JwtTokenService, TokenServiceConfig
from audit.models import AuditEvent
from tests.qa.accounts.helpers import (
    QA_JWT_SECRET,
    QA_STRONG_PASSWORD,
    configure_http_auth,
    make_qa_user,
    secure_client,
)

pytestmark = pytest.mark.integration

BASE_TIME = datetime(2026, 12, 17, 10, 0, 0, tzinfo=UTC)
NEW_PASSWORD = "qa-recovered-strong-password-2026"
ADMIN_NEW_PASSWORD = "qa-admin-recovered-password-2026"
COMMON_PASSWORD = "123456789987654321"


@pytest.mark.django_db
def test_recovery_code_is_8_digits_with_leading_zero_and_only_hash_is_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader = make_qa_user(username="qa_recovery_digits_reader")
    librarian = make_qa_user(
        username="qa_recovery_digits_librarian",
        role=UserRole.Role.LIBRARIAN,
    )

    def constant_randbelow(_limit: int) -> int:
        return 42

    monkeypatch.setattr("accounts.services.secrets.randbelow", constant_randbelow)

    issued = issue_recovery_code(
        librarian,
        int(reader.pk),
        correlation_id=uuid4(),
        now=BASE_TIME,
    )
    assert issued.code == "00000042"
    assert len(issued.code) == 8
    assert issued.code.isdigit()
    assert issued.expires_at - BASE_TIME == RECOVERY_CODE_TTL == timedelta(minutes=15)

    stored = RecoveryCode.objects.get(pk=issued.recovery_code.pk)
    assert stored.code_hash != issued.code
    assert issued.code not in stored.code_hash
    assert len(stored.code_hash) == 64
    assert stored.issued_by_id == librarian.pk
    assert stored.expires_at - stored.created_at == timedelta(minutes=15)

    with connection.cursor() as cursor:
        cursor.execute("SELECT * FROM accounts_recoverycode WHERE id = %s", [stored.pk])
        raw_row = cursor.fetchone()
    assert raw_row is not None
    assert all(issued.code not in str(value) for value in raw_row)

    issued_event = AuditEvent.objects.get(action="user.recovery_code_issued")
    assert issued_event.actor_id == librarian.pk
    assert issued_event.entity_id == reader.pk
    assert issued_event.payload == {}
    assert issued.code not in str(issued_event.payload)

    updated = redeem_recovery_code(issued.code, NEW_PASSWORD, now=BASE_TIME + timedelta(minutes=1))
    assert updated.pk == reader.pk
    updated.refresh_from_db()
    assert updated.check_password(NEW_PASSWORD)
    assert not updated.check_password(QA_STRONG_PASSWORD)


@pytest.mark.django_db
def test_recovery_code_exact_15_minute_boundary_and_no_consume_on_expiry() -> None:
    reader = make_qa_user(username="qa_recovery_boundary_reader")
    librarian = make_qa_user(
        username="qa_recovery_boundary_librarian",
        role=UserRole.Role.LIBRARIAN,
    )
    issued = issue_recovery_code(librarian, int(reader.pk), now=BASE_TIME)
    initial_hash = reader.password
    assert issued.expires_at == BASE_TIME + timedelta(minutes=15)

    with pytest.raises(InvalidRecoveryCodeError):
        redeem_recovery_code(issued.code, NEW_PASSWORD, now=BASE_TIME + timedelta(minutes=15))

    issued.recovery_code.refresh_from_db()
    reader.refresh_from_db()
    assert issued.recovery_code.consumed_at is None
    assert issued.recovery_code.invalidated_at is None
    assert reader.password == initial_hash
    assert reader.auth_version == 0

    updated = redeem_recovery_code(
        issued.code,
        NEW_PASSWORD,
        now=BASE_TIME + timedelta(minutes=15) - timedelta(seconds=1),
    )
    issued.recovery_code.refresh_from_db()
    assert updated.pk == reader.pk
    updated.refresh_from_db()
    assert updated.check_password(NEW_PASSWORD)
    assert issued.recovery_code.consumed_at == BASE_TIME + timedelta(minutes=15) - timedelta(
        seconds=1
    )
    assert updated.auth_version == 1


@pytest.mark.django_db
def test_reissue_invalidates_previous_code(monkeypatch: pytest.MonkeyPatch) -> None:
    reader = make_qa_user(username="qa_recovery_reissue_reader")
    librarian = make_qa_user(
        username="qa_recovery_reissue_librarian",
        role=UserRole.Role.LIBRARIAN,
    )
    values = iter([11, 22])

    def sequential_randbelow(_limit: int) -> int:
        return next(values)

    monkeypatch.setattr("accounts.services.secrets.randbelow", sequential_randbelow)

    first = issue_recovery_code(librarian, int(reader.pk), now=BASE_TIME)
    second = issue_recovery_code(
        librarian,
        int(reader.pk),
        now=BASE_TIME + timedelta(minutes=1),
    )
    assert first.code == "00000011"
    assert second.code == "00000022"
    first.recovery_code.refresh_from_db()
    second.recovery_code.refresh_from_db()
    assert first.recovery_code.invalidated_at is not None
    assert first.recovery_code.consumed_at is None
    assert second.recovery_code.invalidated_at is None
    assert second.recovery_code.consumed_at is None
    assert first.recovery_code.code_hash != second.recovery_code.code_hash

    with pytest.raises(InvalidRecoveryCodeError):
        redeem_recovery_code(first.code, NEW_PASSWORD, now=BASE_TIME + timedelta(minutes=2))
    reader.refresh_from_db()
    assert not reader.check_password(NEW_PASSWORD)

    updated = redeem_recovery_code(
        second.code,
        NEW_PASSWORD,
        now=BASE_TIME + timedelta(minutes=2),
    )
    assert updated.pk == reader.pk
    updated.refresh_from_db()
    assert updated.check_password(NEW_PASSWORD)


@pytest.mark.django_db
def test_password_policy_error_does_not_consume_recovery_code() -> None:
    reader = make_qa_user(username="qa_recovery_policy_reader")
    librarian = make_qa_user(
        username="qa_recovery_policy_librarian",
        role=UserRole.Role.LIBRARIAN,
    )
    issued = issue_recovery_code(librarian, int(reader.pk), now=BASE_TIME)
    initial_hash = reader.password

    for bad_password in ("short", "x" * 14, "x" * 129, COMMON_PASSWORD):
        with pytest.raises(PasswordPolicyError):
            redeem_recovery_code(
                issued.code,
                bad_password,
                now=BASE_TIME + timedelta(minutes=1),
            )
        issued.recovery_code.refresh_from_db()
        reader.refresh_from_db()
        assert issued.recovery_code.consumed_at is None
        assert issued.recovery_code.invalidated_at is None
        assert reader.password == initial_hash
        assert reader.auth_version == 0

    updated = redeem_recovery_code(
        issued.code,
        NEW_PASSWORD,
        now=BASE_TIME + timedelta(minutes=2),
    )
    assert updated.pk == reader.pk
    updated.refresh_from_db()
    assert updated.check_password(NEW_PASSWORD)
    assert updated.auth_version == 1


@pytest.mark.django_db
def test_librarian_issues_only_to_readers_and_admin_to_all() -> None:
    reader = make_qa_user(username="qa_recovery_perm_reader", role=UserRole.Role.READER)
    librarian = make_qa_user(
        username="qa_recovery_perm_librarian",
        role=UserRole.Role.LIBRARIAN,
    )
    second_librarian = make_qa_user(
        username="qa_recovery_perm_librarian2",
        role=UserRole.Role.LIBRARIAN,
    )
    admin = make_qa_user(username="qa_recovery_perm_admin", role=UserRole.Role.ADMIN)

    issued = issue_recovery_code(librarian, int(reader.pk), now=BASE_TIME)
    assert issued.user_id == reader.pk
    assert issued.issued_by_id == librarian.pk
    assert len(issued.code) == 8 and issued.code.isdigit()

    with pytest.raises(AccessDeniedError):
        issue_recovery_code(librarian, int(librarian.pk), now=BASE_TIME)
    with pytest.raises(AccessDeniedError):
        issue_recovery_code(librarian, int(second_librarian.pk), now=BASE_TIME)
    with pytest.raises(AccessDeniedError):
        issue_recovery_code(librarian, int(admin.pk), now=BASE_TIME)
    with pytest.raises(AccessDeniedError):
        issue_recovery_code(reader, int(reader.pk), now=BASE_TIME)
    with pytest.raises(AccessDeniedError):
        issue_recovery_code(reader, int(second_librarian.pk), now=BASE_TIME)

    for target in (reader, librarian, second_librarian, admin):
        admin_issued = issue_recovery_code(admin, int(target.pk), now=BASE_TIME)
        assert admin_issued.user_id == target.pk
        assert admin_issued.issued_by_id == admin.pk
        assert len(admin_issued.code) == 8 and admin_issued.code.isdigit()


@pytest.mark.django_db
def test_recovery_completion_rotates_auth_version_and_revokes_all_jwt_sessions() -> None:
    reader = make_qa_user(username="qa_recovery_sessions_reader")
    librarian = make_qa_user(
        username="qa_recovery_sessions_librarian",
        role=UserRole.Role.LIBRARIAN,
    )
    service = JwtTokenService(
        TokenServiceConfig(
            secret_key=QA_JWT_SECRET,
            issuer="library-system",
            audience="library-api",
        )
    )
    pair_one = service.issue_session(reader)
    pair_two = service.issue_session(reader)
    old_version = reader.auth_version
    assert service.resolve_access(pair_one.access_token).pk == reader.pk
    assert service.resolve_access(pair_two.access_token).pk == reader.pk

    issued = issue_recovery_code(librarian, int(reader.pk))
    updated = redeem_recovery_code(issued.code, NEW_PASSWORD, correlation_id=uuid4())

    updated.refresh_from_db()
    assert updated.pk == reader.pk
    assert updated.auth_version == old_version + 1
    assert updated.check_password(NEW_PASSWORD)
    assert not updated.check_password(QA_STRONG_PASSWORD)

    for pair in (pair_one, pair_two):
        session = RefreshSession.objects.get(pk=pair.session_id)
        assert session.revoked_at is not None
        assert session.revoked_reason == RefreshSession.RevokedReason.RECOVERY
        with pytest.raises(InvalidTokenError):
            service.resolve_access(pair.access_token)
        with pytest.raises(InvalidTokenError):
            service.rotate_refresh(pair.refresh_token)

    event = AuditEvent.objects.get(action="user.recovery_completed")
    assert event.actor_id == librarian.pk
    assert event.entity_id == reader.pk
    assert event.payload == {}
    event_dump = str(event.payload)
    assert NEW_PASSWORD not in event_dump
    assert issued.code not in event_dump

    with pytest.raises(InvalidRecoveryCodeError):
        redeem_recovery_code(issued.code, "qa-another-strong-password-2026")


@pytest.mark.django_db
def test_recovery_completion_invalidates_existing_admin_session(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_http_auth(settings, monkeypatch)
    admin = make_qa_user(
        username="qa_recovery_admin_target",
        password=QA_STRONG_PASSWORD,
        role=UserRole.Role.ADMIN,
        is_staff=True,
    )
    issuer = make_qa_user(
        username="qa_recovery_admin_issuer",
        role=UserRole.Role.ADMIN,
    )
    client = secure_client(raise_request_exception=True)
    client.force_login(admin)
    session = client.session
    session[ADMIN_AUTH_VERSION_SESSION_KEY] = admin.auth_version
    session.save()
    before = client.get("/admin/", secure=True)
    assert before.status_code == 200

    issued = issue_recovery_code(issuer, int(admin.pk))
    old_version = admin.auth_version
    redeem_recovery_code(issued.code, ADMIN_NEW_PASSWORD)

    admin.refresh_from_db()
    assert admin.auth_version == old_version + 1
    assert admin.check_password(ADMIN_NEW_PASSWORD)
    after = client.get("/admin/", secure=True)
    assert after.status_code == 302
    assert "/admin/login/" in after["Location"]
    assert User.objects.filter(pk=admin.pk).exists()
