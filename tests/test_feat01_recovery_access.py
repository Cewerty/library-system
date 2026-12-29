from __future__ import annotations

import threading
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from django.db import connections
from django.utils import timezone

from accounts.access import (
    FORCED_SESSION_MESSAGE,
    RECOVERY_COMPLETED_MESSAGE,
    get_token_service,
    get_user_role,
)
from accounts.errors import (
    AccessDeniedError,
    InvalidRecoveryCodeError,
    InvalidRoleError,
    InvalidTokenError,
    PasswordPolicyError,
    UserNotFoundError,
)
from accounts.models import RecoveryCode, RefreshSession, User
from accounts.services import (
    RECOVERY_CODE_TTL,
    DjangoUserAccessService,
    issue_recovery_code,
    redeem_recovery_code,
    register_user,
)
from audit.models import AuditEvent
from tests.factories import make_loan, make_user
from tests.feat01.failing import FailingAuditRecorder
from tests.feat01.helpers import (
    VALID_PASSWORD,
    configure_auth_settings,
    fetch_csrf,
    secure_client,
)

pytestmark = pytest.mark.integration


def _register_reader() -> User:
    return register_user(
        username="alice",
        first_name="Анна",
        last_name="Соколова",
        faculty="Факультет",
        group="Группа",
        password=VALID_PASSWORD,
    )


@pytest.mark.django_db
def test_issue_recovery_code_permissions_format_hash_expiry_and_reissue(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="reader", role="reader", password=VALID_PASSWORD)
    librarian = make_user(username="librarian", role="librarian")
    admin = make_user(username="admin", role="admin", password=VALID_PASSWORD)
    second_librarian = make_user(username="librarian2", role="librarian")

    # Format: 8 digits, leading zeros preserved, only hash stored.
    random_values = iter([123, 777, 456])

    def fake_randbelow(limit: int) -> int:
        del limit
        return next(random_values)

    monkeypatch.setattr("accounts.services.secrets.randbelow", fake_randbelow)
    issued = issue_recovery_code(librarian, int(reader.pk), correlation_id=uuid4())
    assert issued.code == "00000123"
    assert len(issued.code) == 8 and issued.code.isdigit()
    stored = RecoveryCode.objects.get(pk=issued.recovery_code.pk)
    assert stored.code_hash != issued.code
    assert issued.code not in stored.code_hash
    assert stored.issued_by_id == librarian.pk
    assert stored.expires_at - stored.created_at == RECOVERY_CODE_TTL
    assert timedelta(minutes=15) == RECOVERY_CODE_TTL
    issued_event = AuditEvent.objects.get(action="user.recovery_code_issued")
    assert issued_event.actor_id == librarian.pk
    assert issued_event.entity_id == reader.pk
    assert issued_event.payload == {}

    # Librarian cannot issue to a librarian/admin; admin can; reader cannot issue.
    with pytest.raises(AccessDeniedError):
        issue_recovery_code(librarian, int(second_librarian.pk))
    with pytest.raises(AccessDeniedError):
        issue_recovery_code(librarian, int(admin.pk))
    with pytest.raises(AccessDeniedError):
        issue_recovery_code(reader, int(reader.pk))
    admin_issued = issue_recovery_code(admin, int(librarian.pk))
    assert admin_issued.code.isdigit()

    # Reissue invalidates the previous active code.
    reissued = issue_recovery_code(librarian, int(reader.pk))
    codes = list(RecoveryCode.objects.filter(user=reader).order_by("created_at", "id"))
    assert len(codes) == 2
    assert codes[0].invalidated_at is not None
    assert codes[1].invalidated_at is None
    assert reissued.code == "00000456"
    with pytest.raises(InvalidRecoveryCodeError):
        redeem_recovery_code(issued.code, "another strong password 2026")
    assert reader.check_password(VALID_PASSWORD)


@pytest.mark.django_db
def test_issue_recovery_code_audit_failure_rolls_back_code(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="reader", role="reader", password=VALID_PASSWORD)
    librarian = make_user(username="librarian", role="librarian")
    failing = FailingAuditRecorder()
    before = AuditEvent.objects.count()
    with pytest.raises(RuntimeError):
        issue_recovery_code(librarian, int(reader.pk), recorder=failing)
    assert failing.calls == 1
    assert RecoveryCode.objects.count() == 0
    assert AuditEvent.objects.count() == before


@pytest.mark.django_db
def test_redeem_recovery_code_changes_password_revokes_all_and_audits(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = _register_reader()
    librarian = make_user(username="librarian", role="librarian")
    token_service = get_token_service()
    first_pair = token_service.issue_session(reader)
    second_pair = token_service.issue_session(reader)
    old_version = reader.auth_version
    issued = issue_recovery_code(librarian, int(reader.pk))
    new_password = "новый надёжный пароль 2026"

    updated = redeem_recovery_code(issued.code, new_password)

    updated.refresh_from_db()
    assert updated.pk == reader.pk
    assert updated.check_password(new_password)
    assert not updated.check_password(VALID_PASSWORD)
    assert updated.auth_version == old_version + 1
    for pair in (first_pair, second_pair):
        session = RefreshSession.objects.get(pk=pair.session_id)
        assert session.revoked_at is not None
        assert session.revoked_reason == RefreshSession.RevokedReason.RECOVERY
        with pytest.raises(InvalidTokenError):
            token_service.resolve_access(pair.access_token)
        with pytest.raises(InvalidTokenError):
            token_service.rotate_refresh(pair.refresh_token)
    issued.recovery_code.refresh_from_db()
    assert issued.recovery_code.consumed_at is not None
    event = AuditEvent.objects.get(action="user.recovery_completed")
    assert event.actor_id == librarian.pk
    assert event.entity_id == reader.pk
    assert event.payload == {}
    dump = str(event.payload)
    assert new_password not in dump
    assert issued.code not in dump
    with pytest.raises(InvalidRecoveryCodeError):
        redeem_recovery_code(issued.code, "ещё один новый пароль 2026")


@pytest.mark.django_db
def test_redeem_recovery_code_expiry_exact_boundary_and_policy_before_consume(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="reader", role="reader", password=VALID_PASSWORD)
    librarian = make_user(username="librarian", role="librarian")
    moment = timezone.now()
    issued = issue_recovery_code(librarian, int(reader.pk), now=moment)

    # Weak/invalid new password does not consume the code.
    for bad in ("a" * 14, "a" * 129):
        with pytest.raises(PasswordPolicyError):
            redeem_recovery_code(issued.code, bad, now=moment + timedelta(minutes=1))
    issued.recovery_code.refresh_from_db()
    assert issued.recovery_code.consumed_at is None
    assert reader.check_password(VALID_PASSWORD)

    # Exactly at expiry the code is rejected; just before it succeeds.
    with pytest.raises(InvalidRecoveryCodeError):
        redeem_recovery_code(issued.code, "новый пароль 2026 года", now=moment + RECOVERY_CODE_TTL)
    issued.recovery_code.refresh_from_db()
    assert issued.recovery_code.consumed_at is None
    redeem_recovery_code(
        issued.code,
        "новый пароль 2026 года",
        now=moment + RECOVERY_CODE_TTL - timedelta(seconds=1),
    )
    reader.refresh_from_db()
    assert reader.check_password("новый пароль 2026 года")


@pytest.mark.django_db
def test_redeem_recovery_code_audit_failure_rolls_back_everything(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="reader", role="reader", password=VALID_PASSWORD)
    librarian = make_user(username="librarian", role="librarian")
    token_service = get_token_service()
    pair = token_service.issue_session(reader)
    issued = issue_recovery_code(librarian, int(reader.pk))
    old_password_hash = reader.password
    old_version = reader.auth_version
    failing = FailingAuditRecorder()
    with pytest.raises(RuntimeError):
        redeem_recovery_code(issued.code, "новый пароль 2026 года", recorder=failing)
    reader.refresh_from_db()
    issued.recovery_code.refresh_from_db()
    session = RefreshSession.objects.get(pk=pair.session_id)
    assert reader.password == old_password_hash
    assert reader.auth_version == old_version
    assert issued.recovery_code.consumed_at is None
    assert session.revoked_at is None
    assert token_service.resolve_access(pair.access_token) == reader
    assert AuditEvent.objects.filter(action="user.recovery_completed").count() == 0


@pytest.mark.django_db
def test_recovery_view_form_validation_and_success_without_echo(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="reader", role="reader", password=VALID_PASSWORD)
    librarian = make_user(username="librarian", role="librarian")
    issued = issue_recovery_code(librarian, int(reader.pk))
    client = secure_client()
    csrf = fetch_csrf(client, "/auth/recovery/")
    mismatch = client.post(
        "/auth/recovery/",
        {
            "code": issued.code,
            "password": "новый пароль 2026 года",
            "confirm_password": "другой пароль 2026 года",
            "csrfmiddlewaretoken": csrf,
        },
        secure=True,
    )
    assert mismatch.status_code == 200
    html = mismatch.content.decode()
    assert "Пароли не совпадают" in html
    assert issued.code not in html
    assert "новый пароль 2026 года" not in html
    issued.recovery_code.refresh_from_db()
    assert issued.recovery_code.consumed_at is None
    assert reader.check_password(VALID_PASSWORD)

    csrf = fetch_csrf(client, "/auth/recovery/")
    success = client.post(
        "/auth/recovery/",
        {
            "code": issued.code,
            "password": "новый пароль 2026 года",
            "confirm_password": "новый пароль 2026 года",
            "csrfmiddlewaretoken": csrf,
        },
        secure=True,
        follow=True,
    )
    assert success.status_code == 200
    assert success.redirect_chain[-1][0] == "/auth/login/"
    assert RECOVERY_COMPLETED_MESSAGE in success.content.decode()
    reader.refresh_from_db()
    assert reader.check_password("новый пароль 2026 года")

    # Login sessions issued before recovery become invalid on the next request.
    old_client = secure_client()
    login_csrf = fetch_csrf(old_client, "/auth/login/")
    login = old_client.post(
        "/auth/login/",
        {
            "username": "reader",
            "password": "новый пароль 2026 года",
            "csrfmiddlewaretoken": login_csrf,
        },
        secure=True,
    )
    assert login.status_code == 302
    assert old_client.get("/account/", secure=True).status_code == 200
    csrf2 = fetch_csrf(client, "/auth/recovery/")
    issued2 = issue_recovery_code(librarian, int(reader.pk))
    assert csrf2
    client.post(
        "/auth/recovery/",
        {
            "code": issued2.code,
            "password": "ещё один пароль 2026",
            "confirm_password": "ещё один пароль 2026",
            "csrfmiddlewaretoken": csrf2,
        },
        secure=True,
    )
    forced = old_client.get("/account/", secure=True, follow=True)
    assert forced.redirect_chain[-1][0] == "/auth/login/"
    assert FORCED_SESSION_MESSAGE in forced.content.decode()


@pytest.mark.django_db(transaction=True)
def test_parallel_recovery_redemption_only_one_wins(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="reader", role="reader", password=VALID_PASSWORD)
    librarian = make_user(username="librarian", role="librarian")
    issued = issue_recovery_code(librarian, int(reader.pk))
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()
    passwords = ["первый новый пароль 2026", "второй новый пароль 2026"]

    def worker(password: str) -> None:
        try:
            barrier.wait(timeout=10)
            redeem_recovery_code(issued.code, password)
            with lock:
                outcomes.append("success")
        except InvalidRecoveryCodeError:
            with lock:
                outcomes.append("invalid")
        except BaseException:
            with lock:
                outcomes.append("error")
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker, args=(pwd,)) for pwd in passwords]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
        assert not thread.is_alive()
    assert outcomes.count("success") == 1
    assert outcomes.count("invalid") == 1
    reader.refresh_from_db()
    assert any(reader.check_password(pwd) for pwd in passwords)
    assert AuditEvent.objects.filter(action="user.recovery_completed").count() == 1


@pytest.mark.django_db
def test_access_service_permissions_roles_deactivation_loans_and_rollback(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="reader", role="reader", password=VALID_PASSWORD)
    librarian = make_user(username="librarian", role="librarian")
    admin = make_user(username="admin", role="admin", password=VALID_PASSWORD)
    loan = make_loan(reader=reader)
    original_due = loan.due_date
    original_status = loan.status
    service = DjangoUserAccessService()
    token_service = get_token_service()
    pair = token_service.issue_session(reader)

    with pytest.raises(AccessDeniedError):
        service.assign_role(librarian, int(reader.pk), "admin", correlation_id=uuid4())
    with pytest.raises(AccessDeniedError):
        service.assign_role(reader, int(reader.pk), "admin", correlation_id=uuid4())
    with pytest.raises(InvalidRoleError):
        service.assign_role(admin, int(reader.pk), "superuser", correlation_id=uuid4())
    with pytest.raises(UserNotFoundError):
        service.assign_role(admin, 999999, "reader", correlation_id=uuid4())
    with pytest.raises(AccessDeniedError):
        service.deactivate_user(librarian, int(reader.pk), correlation_id=uuid4())

    changed = service.assign_role(admin, int(reader.pk), "librarian", correlation_id=uuid4())
    assert changed.role == "librarian"
    assert get_user_role(reader) == "librarian"
    event = AuditEvent.objects.get(action="user.roles_changed")
    assert event.actor_id == admin.pk
    assert event.entity_id == reader.pk
    assert event.payload == {"roles_before": ["reader"], "roles_after": ["librarian"]}

    deactivated = service.deactivate_user(admin, int(reader.pk), correlation_id=uuid4())
    deactivated.refresh_from_db()
    assert deactivated.is_active is False
    assert deactivated.auth_version == 1
    loan.refresh_from_db()
    assert loan.status == original_status
    assert loan.due_date == original_due
    assert loan.closed_at is None
    session = RefreshSession.objects.get(pk=pair.session_id)
    assert session.revoked_at is not None
    assert session.revoked_reason == RefreshSession.RevokedReason.DEACTIVATION
    with pytest.raises(InvalidTokenError):
        token_service.resolve_access(pair.access_token)
    with pytest.raises(InvalidTokenError):
        token_service.rotate_refresh(pair.refresh_token)
    deact_event = AuditEvent.objects.get(action="user.deactivated")
    assert deact_event.actor_id == admin.pk
    assert deact_event.entity_id == reader.pk
    assert deact_event.payload == {"is_active_before": True, "is_active_after": False}

    reactivated = service.reactivate_user(admin, int(reader.pk), correlation_id=uuid4())
    assert reactivated.is_active is True
    with pytest.raises(InvalidTokenError):
        token_service.resolve_access(pair.access_token)
    with pytest.raises(InvalidTokenError):
        token_service.rotate_refresh(pair.refresh_token)
    react_event = AuditEvent.objects.get(action="user.reactivated")
    assert react_event.payload == {"is_active_before": False, "is_active_after": True}

    # Audit failure rolls back deactivation, auth_version and session revocation.
    fresh_pair = token_service.issue_session(reactivated)
    failing = FailingAuditRecorder()
    failing_service = DjangoUserAccessService(recorder=failing)
    with pytest.raises(RuntimeError):
        failing_service.deactivate_user(admin, int(reader.pk), correlation_id=uuid4())
    reactivated.refresh_from_db()
    fresh_pair_session = RefreshSession.objects.get(pk=fresh_pair.session_id)
    assert reactivated.is_active is True
    assert fresh_pair_session.revoked_at is None
    assert token_service.resolve_access(fresh_pair.access_token) == reactivated


@pytest.mark.django_db
def test_jwt_role_checks_use_current_db_role_and_sessions_do_not_cross_contours(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="reader", role="reader", password=VALID_PASSWORD)
    admin = make_user(username="admin", role="admin", is_staff=True)
    client = secure_client()
    csrf = fetch_csrf(client, "/auth/login/")
    login = client.post(
        "/auth/login/",
        {"username": "reader", "password": VALID_PASSWORD, "csrfmiddlewaretoken": csrf},
        secure=True,
    )
    assert login.status_code == 302
    denied = client.get("/probe/librarian/", secure=True)
    assert denied.status_code == 403
    DjangoUserAccessService().assign_role(
        admin, int(reader.pk), "librarian", correlation_id=uuid4()
    )
    allowed = client.get("/probe/librarian/", secure=True)
    assert allowed.status_code == 200
    assert allowed.content == b"librarian-probe-ok"

    # JWT access does not open Admin without a staff session.
    admin_probe = client.get("/admin/", secure=True)
    assert admin_probe.status_code == 302
    assert "/admin/login/" in admin_probe["Location"]

    # Django/staff session does not authenticate ordinary JWT routes.
    staff_client = secure_client()
    staff_client.force_login(admin)
    account = staff_client.get("/account/", secure=True)
    assert account.status_code == 302
    assert account["Location"] == "/auth/login/"


@pytest.mark.django_db(transaction=True)
def test_concurrent_refresh_and_deactivation_leave_no_valid_tokens(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="reader", role="reader", password=VALID_PASSWORD)
    admin = make_user(username="admin", role="admin", password=VALID_PASSWORD)
    token_service = get_token_service()
    pair = token_service.issue_session(reader)
    barrier = threading.Barrier(2)
    outcomes: dict[str, str] = {}
    lock = threading.Lock()

    def refresh_worker() -> None:
        try:
            barrier.wait(timeout=10)
            rotated = token_service.rotate_refresh(pair.refresh_token)
            with lock:
                outcomes["refresh"] = "rotated"
                outcomes["access"] = rotated.access_token
        except InvalidTokenError:
            with lock:
                outcomes["refresh"] = "rejected"
        except BaseException:
            with lock:
                outcomes["refresh"] = "error"
        finally:
            connections.close_all()

    def deactivate_worker() -> None:
        try:
            barrier.wait(timeout=10)
            DjangoUserAccessService().deactivate_user(admin, int(reader.pk), correlation_id=uuid4())
            with lock:
                outcomes["deactivate"] = "done"
        except BaseException:
            with lock:
                outcomes["deactivate"] = "error"
        finally:
            connections.close_all()

    threads = [
        threading.Thread(target=refresh_worker),
        threading.Thread(target=deactivate_worker),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
        assert not thread.is_alive()
    assert outcomes["deactivate"] == "done"
    assert outcomes["refresh"] in {"rotated", "rejected"}
    reader.refresh_from_db()
    assert reader.is_active is False
    for session in RefreshSession.objects.filter(user=reader):
        assert session.revoked_at is not None
    if "access" in outcomes:
        with pytest.raises(InvalidTokenError):
            token_service.resolve_access(outcomes["access"])
    assert AuditEvent.objects.filter(action="user.deactivated").count() == 1
