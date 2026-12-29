"""Independent QA checks for AC-AUTH-07 with an ACTIVE loan and rollback."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from django.utils import timezone

from accounts.cookies import ACCESS_COOKIE_NAME, REFRESH_COOKIE_NAME
from accounts.models import RefreshSession, UserRole
from accounts.services import DjangoUserAccessService
from accounts.tokens import JwtTokenService, TokenServiceConfig
from audit.models import AuditEvent
from catalog.models import BookCopy
from circulation.contracts import InactiveReaderError
from circulation.models import Loan
from circulation.queries import default_due_date
from circulation.services import CirculationService
from tests.qa.accounts.helpers import (
    QA_JWT_SECRET,
    QA_STRONG_PASSWORD,
    QaFailingAuditRecorder,
    bearer_refresh_sid,
    configure_http_auth,
    csrf_token_from_html,
    fetch_csrf,
    make_qa_user,
    secure_client,
)
from tests.qa.fixtures.catalog import QaCatalog
from tests.qa.fixtures.identities import SYNTHETIC_PASSWORD, QaIdentities
from tests.qa.fixtures.loans import QaLoans

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def _admin_login(client: Any, username: str) -> Any:
    token = fetch_csrf(client, "/admin/login/")
    return client.post(
        "/admin/login/",
        {
            "username": username,
            "password": SYNTHETIC_PASSWORD,
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )


def _jwt_login(client: Any, username: str, password: str) -> Any:
    token = fetch_csrf(client, "/auth/login/")
    return client.post(
        "/auth/login/",
        {
            "username": username,
            "password": password,
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )


def test_ac_auth_07_admin_deactivation_with_active_loan_and_token_revocation(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    qa_identities: QaIdentities,
    qa_loans: QaLoans,
    qa_catalog: QaCatalog,
) -> None:
    configure_http_auth(settings, monkeypatch)
    admin = qa_identities.admin
    reader = qa_identities.r1
    loan = qa_loans.active
    assert admin.pk is not None and reader.pk is not None and loan.pk is not None

    admin_client = secure_client(enforce_csrf_checks=True)
    assert _admin_login(admin_client, admin.username).status_code == 302
    reader_client = secure_client(enforce_csrf_checks=True)
    login = _jwt_login(reader_client, reader.username, SYNTHETIC_PASSWORD)
    assert login.status_code == 302
    assert reader_client.cookies[ACCESS_COOKIE_NAME].value
    old_refresh = reader_client.cookies[REFRESH_COOKIE_NAME].value
    old_sid = bearer_refresh_sid(old_refresh)

    original_loan = (
        loan.status,
        loan.issued_at,
        loan.due_date,
        loan.closed_at,
        int(loan.copy_id),
        int(loan.reader_id),
    )
    original_version = reader.auth_version

    # The warning lists the active loan and does not mutate anything by itself.
    warning = admin_client.get(
        f"/admin/accounts/user/{reader.pk}/deactivate/",
        secure=True,
    )
    assert warning.status_code == 200
    assert warning["Cache-Control"] == "no-store"
    warning_html = warning.content.decode()
    assert "активные займы" in warning_html
    assert loan.copy.book.title in warning_html
    assert 'name="confirm"' in warning_html
    reader.refresh_from_db()
    assert reader.is_active is True
    assert reader.auth_version == original_version
    assert not AuditEvent.objects.filter(
        action="user.deactivated", entity_id=int(reader.pk)
    ).exists()

    # A POST without explicit confirmation is rejected without side effects.
    csrf = csrf_token_from_html(warning_html)
    no_confirm = admin_client.post(
        f"/admin/accounts/user/{reader.pk}/deactivate/",
        {"csrfmiddlewaretoken": csrf},
        secure=True,
    )
    assert no_confirm.status_code == 200
    assert "Подтвердите деактивацию" in no_confirm.content.decode()
    reader.refresh_from_db()
    loan.refresh_from_db()
    assert reader.is_active is True
    assert _loan_row(loan) == original_loan
    assert not AuditEvent.objects.filter(
        action="user.deactivated", entity_id=int(reader.pk)
    ).exists()

    csrf = csrf_token_from_html(no_confirm.content.decode())
    deactivated = admin_client.post(
        f"/admin/accounts/user/{reader.pk}/deactivate/",
        {"confirm": "yes", "csrfmiddlewaretoken": csrf},
        secure=True,
    )
    assert deactivated.status_code == 302
    assert deactivated["Location"] == f"/admin/accounts/user/{reader.pk}/change/"

    reader.refresh_from_db()
    assert reader.is_active is False
    assert reader.auth_version == original_version + 1
    loan.refresh_from_db()
    assert _loan_row(loan) == original_loan
    events = list(AuditEvent.objects.filter(action="user.deactivated", entity_id=int(reader.pk)))
    assert len(events) == 1
    assert events[0].actor_id == int(admin.pk)
    assert events[0].entity_type == "user"
    assert events[0].payload == {
        "is_active_before": True,
        "is_active_after": False,
    }
    assert events[0].correlation_id is not None

    sessions = list(RefreshSession.objects.filter(user=reader))
    assert sessions
    assert all(
        session.revoked_at is not None
        and session.revoked_reason == RefreshSession.RevokedReason.DEACTIVATION
        for session in sessions
    )
    assert RefreshSession.objects.get(pk=old_sid).revoked_at is not None

    # Both previously issued JWTs are rejected after deactivation.
    account = reader_client.get("/account/", secure=True)
    assert account.status_code == 302
    assert account["Location"].startswith("/auth/login/")
    refresh_csrf = fetch_csrf(reader_client, "/auth/login/")
    refresh = reader_client.post(
        "/auth/session/refresh/",
        {"csrfmiddlewaretoken": refresh_csrf},
        secure=True,
    )
    assert refresh.status_code == 401

    # New issuance is blocked, while the existing active loan remains unchanged
    # and can still be returned by staff; overdue is derived from the same row.
    new_copy = BookCopy.objects.create(
        book=qa_catalog.book_for_copies,
        inventory_number=f"QA-DEACT-{uuid4().hex[:12]}",
        status=BookCopy.Status.OK,
    )
    with pytest.raises(InactiveReaderError):
        CirculationService().issue_loan(
            admin,
            reader_id=int(reader.pk),
            copy_id=int(new_copy.pk),
            due_date=loan.due_date,
            correlation_id=uuid4(),
        )
    assert not Loan.objects.filter(copy=new_copy).exists()
    returned = CirculationService().return_loan(
        admin,
        loan_id=int(loan.pk),
        copy_status=BookCopy.Status.OK,
        idempotency_key=uuid4(),
        correlation_id=uuid4(),
    )
    assert returned.loan_id == int(loan.pk)
    loan.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert loan.closed_at is not None

    # Reactivation is explicit and does not revive old access/refresh tokens.
    change = admin_client.get(
        f"/admin/accounts/user/{reader.pk}/change/",
        secure=True,
    )
    assert change.status_code == 200
    change_csrf = csrf_token_from_html(change.content.decode())
    reactivated = admin_client.post(
        f"/admin/accounts/user/{reader.pk}/reactivate/",
        {"csrfmiddlewaretoken": change_csrf},
        secure=True,
    )
    assert reactivated.status_code == 302
    reader.refresh_from_db()
    assert reader.is_active is True
    assert (
        AuditEvent.objects.filter(action="user.reactivated", entity_id=int(reader.pk)).count() == 1
    )
    assert reader_client.get("/account/", secure=True).status_code == 302
    refresh_csrf = fetch_csrf(reader_client, "/auth/login/")
    assert (
        reader_client.post(
            "/auth/session/refresh/",
            {"csrfmiddlewaretoken": refresh_csrf},
            secure=True,
        ).status_code
        == 401
    )


def _loan_row(loan: Loan) -> tuple[object, ...]:
    return (
        loan.status,
        loan.issued_at,
        loan.due_date,
        loan.closed_at,
        int(loan.copy_id),
        int(loan.reader_id),
    )


def test_ac_auth_07_audit_failure_rolls_back_deactivation_and_revocation(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    qa_identities: QaIdentities,
    qa_catalog: QaCatalog,
) -> None:
    configure_http_auth(settings, monkeypatch)
    admin = qa_identities.admin
    reader = make_qa_user(
        username=f"qa_deact_rb_{uuid4().hex[:8]}",
        password=QA_STRONG_PASSWORD,
        role=UserRole.Role.READER.value,
    )
    assert reader.pk is not None
    copy = BookCopy.objects.create(
        book=qa_catalog.book_for_copies,
        inventory_number=f"QA-DEACT-RB-{uuid4().hex[:12]}",
        status=BookCopy.Status.OK,
    )
    now = timezone.now()
    loan = Loan.objects.create(
        copy=copy,
        reader=reader,
        issued_at=now - timedelta(days=1),
        due_date=default_due_date(),
        status=Loan.Status.ACTIVE,
        closed_at=None,
    )
    token_service = JwtTokenService(
        TokenServiceConfig(
            secret_key=QA_JWT_SECRET,
            issuer="library-system",
            audience="library-api",
        )
    )
    pair = token_service.issue_session(reader)
    old_version = reader.auth_version
    original_loan = _loan_row(loan)
    recorder = QaFailingAuditRecorder()

    with pytest.raises(RuntimeError, match="qa audit failure"):
        DjangoUserAccessService(recorder=recorder).deactivate_user(
            admin,
            int(reader.pk),
            correlation_id=uuid4(),
        )
    assert recorder.calls == 1

    reader.refresh_from_db()
    loan.refresh_from_db()
    session = RefreshSession.objects.get(pk=pair.session_id)
    assert reader.is_active is True
    assert reader.auth_version == old_version
    assert session.revoked_at is None
    assert _loan_row(loan) == original_loan
    assert not AuditEvent.objects.filter(
        action="user.deactivated", entity_id=int(reader.pk)
    ).exists()
