from __future__ import annotations

import logging
import re
from typing import Any
from uuid import uuid4

import pytest

from accounts.models import RecoveryCode, UserRole
from audit.models import AuditEvent
from circulation.contracts import InactiveReaderError, ReturnResult
from circulation.services import CirculationService
from tests.factories import make_book_copy, make_loan, make_user
from tests.feat01.helpers import (
    VALID_PASSWORD,
    extract_csrf,
    fetch_csrf,
    secure_client,
)
from tests.feat04.staff_helper import (
    admin_csrf,
    login_admin,
    make_admin,
    make_librarian,
)
from tests.feat04.staff_helper import staff_env as _staff_env_fixture

_ = _staff_env_fixture

pytestmark = pytest.mark.integration

CODE_RE = re.compile(r"<code>(\d{8})</code>")


@pytest.mark.django_db
def test_admin_assign_role_deactivate_reactivate_through_services_with_audit(
    staff_env: Any,
) -> None:
    admin = make_admin("admin_ops")
    target = make_user(username="reader_ops", role="reader", password=VALID_PASSWORD)
    loan = make_loan(reader=target)
    original_due = loan.due_date
    original_status = loan.status
    client = secure_client(enforce_csrf_checks=True)
    login_admin(client, username="admin_ops")

    change_page = client.get(f"/admin/accounts/user/{target.pk}/change/", secure=True)
    assert change_page.status_code == 200
    html = change_page.content.decode()
    assert f'action="/admin/accounts/user/{target.pk}/assign-role/"' in html
    assert f'href="/admin/accounts/user/{target.pk}/deactivate/"' in html
    assert "/admin/accounts/user/recovery-code/" in html
    for forbidden_input in (
        'name="is_staff"',
        'name="is_superuser"',
        'name="groups"',
        'name="user_permissions"',
        'name="password"',
    ):
        assert forbidden_input not in html
    # Role name in our custom action form is allowed; Django direct fields are not.
    assert 'name="role"' in html
    token = extract_csrf(html)
    assign = client.post(
        f"/admin/accounts/user/{target.pk}/assign-role/",
        {"role": "librarian", "csrfmiddlewaretoken": token},
        secure=True,
    )
    assert assign.status_code == 302
    assert assign["Location"] == f"/admin/accounts/user/{target.pk}/change/"
    target.refresh_from_db()
    assert UserRole.objects.get(pk=target.pk).role == "librarian"
    assert target.is_staff is True
    assert target.user_permissions.filter(
        content_type__app_label="catalog",
        codename="change_book",
    ).exists()
    role_event = AuditEvent.objects.get(action="user.roles_changed")
    assert role_event.actor_id == admin.pk
    assert role_event.entity_id == target.pk
    assert role_event.payload == {
        "roles_before": ["reader"],
        "roles_after": ["librarian"],
    }

    # Invalid role and GET do not mutate or create audit events.
    invalid = client.post(
        f"/admin/accounts/user/{target.pk}/assign-role/",
        {"role": "superuser", "csrfmiddlewaretoken": token},
        secure=True,
    )
    assert invalid.status_code == 302
    assert UserRole.objects.get(pk=target.pk).role == "librarian"
    assert AuditEvent.objects.filter(action="user.roles_changed").count() == 1
    method_not_allowed = client.get(
        f"/admin/accounts/user/{target.pk}/assign-role/",
        secure=True,
    )
    assert method_not_allowed.status_code == 405

    # Restore reader role for deactivation flow and check active loan warning.
    client.post(
        f"/admin/accounts/user/{target.pk}/assign-role/",
        {"role": "reader", "csrfmiddlewaretoken": token},
        secure=True,
    )
    target.refresh_from_db()
    assert UserRole.objects.get(pk=target.pk).role == "reader"
    assert target.is_staff is False
    audit_before_deactivate = AuditEvent.objects.filter(action="user.deactivated").count()
    warning = client.get(f"/admin/accounts/user/{target.pk}/deactivate/", secure=True)
    assert warning.status_code == 200
    warning_html = warning.content.decode()
    assert warning["Cache-Control"] == "no-store"
    assert "активные займы" in warning_html
    assert loan.copy.book.title in warning_html
    assert 'name="confirm"' in warning_html
    assert target.is_active is True
    assert AuditEvent.objects.filter(action="user.deactivated").count() == audit_before_deactivate
    no_confirm = client.post(
        f"/admin/accounts/user/{target.pk}/deactivate/",
        {"csrfmiddlewaretoken": token},
        secure=True,
    )
    assert no_confirm.status_code == 200
    assert "Подтвердите деактивацию" in no_confirm.content.decode()
    target.refresh_from_db()
    assert target.is_active is True
    assert AuditEvent.objects.filter(action="user.deactivated").count() == audit_before_deactivate

    old_version = target.auth_version
    deactivated = client.post(
        f"/admin/accounts/user/{target.pk}/deactivate/",
        {"confirm": "yes", "csrfmiddlewaretoken": token},
        secure=True,
    )
    assert deactivated.status_code == 302
    assert deactivated["Location"] == f"/admin/accounts/user/{target.pk}/change/"
    target.refresh_from_db()
    assert target.is_active is False
    assert target.auth_version == old_version + 1
    loan.refresh_from_db()
    assert loan.status == original_status == "ACTIVE"
    assert loan.due_date == original_due
    assert loan.closed_at is None
    deact_event = AuditEvent.objects.get(action="user.deactivated")
    assert deact_event.actor_id == admin.pk
    assert deact_event.entity_id == target.pk
    assert deact_event.payload == {"is_active_before": True, "is_active_after": False}

    # New issuance to deactivated reader is blocked; return/loss remains possible.
    new_copy = make_book_copy()
    with pytest.raises(InactiveReaderError):
        CirculationService().issue_loan(
            admin,
            reader_id=int(target.pk),
            copy_id=int(new_copy.pk),
            due_date=original_due,
            correlation_id=uuid4(),
        )
    returned = CirculationService().return_loan(
        admin,
        loan_id=int(loan.pk),
        copy_status="OK",
        idempotency_key=uuid4(),
        correlation_id=uuid4(),
    )
    assert isinstance(returned, ReturnResult)
    loan.refresh_from_db()
    assert loan.status == "RETURNED"

    # Reactivation is explicit and audited; old sessions stay revoked.
    get_reactivate = client.get(
        f"/admin/accounts/user/{target.pk}/reactivate/",
        secure=True,
    )
    assert get_reactivate.status_code == 405
    reactivated = client.post(
        f"/admin/accounts/user/{target.pk}/reactivate/",
        {"csrfmiddlewaretoken": token},
        secure=True,
    )
    assert reactivated.status_code == 302
    target.refresh_from_db()
    assert target.is_active is True
    react_event = AuditEvent.objects.get(action="user.reactivated")
    assert react_event.actor_id == admin.pk
    assert react_event.entity_id == target.pk
    assert react_event.payload == {"is_active_before": False, "is_active_after": True}


@pytest.mark.django_db
def test_librarian_cannot_list_edit_promote_or_deactivate_users(
    staff_env: Any,
) -> None:
    admin = make_admin("admin_guard")
    make_librarian(admin, "librarian_guard")
    reader = make_user(username="reader_guard", role="reader", password=VALID_PASSWORD)
    client = secure_client(enforce_csrf_checks=True)
    login_admin(client, username="librarian_guard")
    index_page = client.get("/admin/", secure=True)
    assert index_page.status_code == 200
    assert "/admin/accounts/user/recovery-code/" in index_page.content.decode()
    token = admin_csrf(client)
    assert client.get("/admin/accounts/user/", secure=True).status_code == 403
    assert client.get(f"/admin/accounts/user/{reader.pk}/change/", secure=True).status_code == 403
    assert client.get("/admin/accounts/user/add/", secure=True).status_code == 403
    assert (
        client.get(f"/admin/accounts/user/{reader.pk}/deactivate/", secure=True).status_code == 403
    )
    assert (
        client.get(f"/admin/accounts/user/{reader.pk}/reactivate/", secure=True).status_code == 403
    )
    assign = client.post(
        f"/admin/accounts/user/{reader.pk}/assign-role/",
        {"role": "admin", "csrfmiddlewaretoken": token},
        secure=True,
    )
    assert assign.status_code == 403
    deactivate = client.post(
        f"/admin/accounts/user/{reader.pk}/deactivate/",
        {"confirm": "yes", "csrfmiddlewaretoken": token},
        secure=True,
    )
    assert deactivate.status_code == 403
    reactivate = client.post(
        f"/admin/accounts/user/{reader.pk}/reactivate/",
        {"csrfmiddlewaretoken": token},
        secure=True,
    )
    assert reactivate.status_code == 403
    reader.refresh_from_db()
    assert reader.is_active is True
    assert UserRole.objects.get(pk=reader.pk).role == "reader"
    assert UserRole.objects.filter(pk=reader.pk, role="admin").exists() is False
    assert AuditEvent.objects.filter(action="user.roles_changed").count() == 1
    assert AuditEvent.objects.filter(action="user.deactivated").count() == 0
    assert AuditEvent.objects.filter(action="user.reactivated").count() == 0
    assert (
        client.get(f"/admin/accounts/userrole/{reader.pk}/change/", secure=True).status_code == 403
    )


@pytest.mark.django_db
def test_recovery_code_issuance_form_permissions_no_store_and_no_secret_leaks(
    staff_env: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    admin = make_admin("admin_recovery")
    librarian = make_librarian(admin, "librarian_recovery")
    other_librarian = make_librarian(admin, "librarian_recovery_target")
    reader = make_user(username="reader_recovery", role="reader", password=VALID_PASSWORD)
    url = "/admin/accounts/user/recovery-code/"

    # Anonymous and reader-session access are denied; GET creates no code.
    anonymous = secure_client()
    anon = anonymous.get(url, secure=True)
    assert anon.status_code == 302
    assert "/admin/login/" in anon["Location"]
    assert RecoveryCode.objects.count() == 0

    lib_client = secure_client(enforce_csrf_checks=True)
    login_admin(lib_client, username=librarian.username)
    form_page = lib_client.get(url, secure=True)
    assert form_page.status_code == 200
    assert form_page["Cache-Control"] == "no-store"
    assert RecoveryCode.objects.count() == 0
    form_token = extract_csrf(form_page.content.decode())
    prefill = lib_client.get(f"{url}?username=reader_recovery", secure=True)
    assert prefill.status_code == 200
    assert "reader_recovery" in prefill.content.decode()
    # CSRF is required for issuance.
    no_csrf = lib_client.post(url, {"username": reader.username}, secure=True)
    assert no_csrf.status_code == 403
    assert RecoveryCode.objects.count() == 0

    with caplog.at_level(logging.DEBUG):
        issued = lib_client.post(
            url,
            {
                "username": reader.username,
                "csrfmiddlewaretoken": form_token,
            },
            secure=True,
        )
    assert issued.status_code == 200
    assert issued["Cache-Control"] == "no-store"
    html = issued.content.decode()
    match = CODE_RE.search(html)
    assert match is not None
    code = match.group(1)
    assert len(code) == 8 and code.isdigit()
    assert RecoveryCode.objects.count() == 1
    stored = RecoveryCode.objects.get()
    assert stored.code_hash != code
    assert code not in stored.code_hash
    event = AuditEvent.objects.get(action="user.recovery_code_issued")
    assert event.actor_id == librarian.pk
    assert event.entity_id == reader.pk
    assert event.payload == {}
    assert code not in str(event.payload)
    assert code not in str(event)
    assert code not in caplog.text
    assert code not in str(dict(lib_client.session.items()))
    messages_cookie = lib_client.cookies.get("messages")
    assert messages_cookie is None or code not in messages_cookie.value
    assert code not in issued.cookies
    assert "no-store" in issued["Cache-Control"]
    # Librarians cannot open the admin-only user change page, so no dead link.
    assert f'href="/admin/accounts/user/{reader.pk}/change/"' not in html
    assert (
        lib_client.get(f"/admin/accounts/user/{reader.pk}/change/", secure=True).status_code == 403
    )
    # GET after success still returns only the form, never the code.
    later = lib_client.get(url, secure=True)
    assert later.status_code == 200
    assert code not in later.content.decode()

    # Librarian may issue only to readers, never to staff/admin accounts.
    token = extract_csrf(later.content.decode())
    for target_username in (other_librarian.username, admin.username):
        denied = lib_client.post(
            url,
            {
                "username": target_username,
                "csrfmiddlewaretoken": token,
            },
            secure=True,
        )
        assert denied.status_code == 200
        denied_html = denied.content.decode()
        assert "Недостаточно прав для выдачи кода" in denied_html
        assert CODE_RE.search(denied_html) is None
        assert RecoveryCode.objects.count() == 1
    assert AuditEvent.objects.filter(action="user.recovery_code_issued").count() == 1

    # Admin may issue a code to any allowed account (including staff).
    admin_client = secure_client(enforce_csrf_checks=True)
    login_admin(admin_client, username=admin.username)
    admin_form = admin_client.get(url, secure=True)
    assert admin_form.status_code == 200
    admin_token = extract_csrf(admin_form.content.decode())
    admin_issued = admin_client.post(
        url,
        {
            "username": other_librarian.username,
            "csrfmiddlewaretoken": admin_token,
        },
        secure=True,
    )
    assert admin_issued.status_code == 200
    assert admin_issued["Cache-Control"] == "no-store"
    admin_html = admin_issued.content.decode()
    assert f'href="/admin/accounts/user/{other_librarian.pk}/change/"' in admin_html
    admin_match = CODE_RE.search(admin_html)
    assert admin_match is not None
    assert admin_match.group(1) != code
    assert RecoveryCode.objects.count() == 2
    admin_event = (
        AuditEvent.objects.filter(action="user.recovery_code_issued").order_by("id").last()
    )
    assert admin_event is not None
    assert admin_event.actor_id == admin.pk
    assert admin_event.entity_id == other_librarian.pk
    assert admin_event.payload == {}
    assert admin_match.group(1) not in str(admin_event)

    # Redemption remains on the existing user route; issued code works there.
    recovery_client = secure_client()
    csrf = fetch_csrf(recovery_client, "/auth/recovery/")
    redeem = recovery_client.post(
        "/auth/recovery/",
        {
            "code": admin_match.group(1),
            "password": "новый пароль для библиотекаря 2026",
            "confirm_password": "новый пароль для библиотекаря 2026",
            "csrfmiddlewaretoken": csrf,
        },
        secure=True,
    )
    assert redeem.status_code == 302
    assert redeem["Location"] == "/auth/login/"
    other_librarian.refresh_from_db()
    assert other_librarian.check_password("новый пароль для библиотекаря 2026")


@pytest.mark.django_db
def test_admin_user_role_change_page_shows_readonly_profile_and_actions(
    staff_env: Any,
) -> None:
    admin = make_admin("admin_page")
    reader = make_user(username="reader_page", role="reader", password=VALID_PASSWORD)
    client = secure_client()
    login_admin(client, username=admin.username)
    page = client.get(f"/admin/accounts/user/{reader.pk}/change/", secure=True)
    assert page.status_code == 200
    html = page.content.decode()
    assert reader.username in html
    assert "Управление аккаунтом" in html
    assert 'name="is_staff"' not in html
    assert 'name="groups"' not in html
    assert 'name="user_permissions"' not in html
    assert 'name="password"' not in html
    assert "Читатель" in html
