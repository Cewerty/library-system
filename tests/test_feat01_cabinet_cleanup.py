# ruff: noqa: RUF001
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from io import StringIO
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

from accounts.access import FORCED_SESSION_MESSAGE
from accounts.models import RecoveryCode, RefreshSession, User
from accounts.services import DjangoUserAccessService
from audit.models import AuditEvent
from catalog.models import BookCopy
from circulation.models import Loan
from tests.factories import make_book, make_book_copy, make_loan, make_user
from tests.feat01.helpers import (
    VALID_PASSWORD,
    configure_auth_settings,
    fetch_csrf,
    secure_client,
)

pytestmark = pytest.mark.integration
CLUB_TZ = ZoneInfo("Asia/Yekaterinburg")


def _login_client(username: str) -> Client:
    client = secure_client()
    token = fetch_csrf(client, "/auth/login/")
    response = client.post(
        "/auth/login/",
        {"username": username, "password": VALID_PASSWORD, "csrfmiddlewaretoken": token},
        secure=True,
    )
    assert response.status_code == 302
    return client


@pytest.mark.django_db
def test_cabinet_shows_only_own_active_overdue_history_and_ignores_params(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    now = timezone.now()
    local_today = now.astimezone(CLUB_TZ).date()
    reader = make_user(username="reader_one", password=VALID_PASSWORD)
    other = make_user(username="reader_two", password=VALID_PASSWORD)
    other_loan = make_loan(
        copy=make_book_copy(book=make_book(title="Чужая книга")),
        reader=other,
        issued_at=now - timedelta(days=2),
        due_date=local_today + timedelta(days=3),
    )
    active_loan = make_loan(
        copy=make_book_copy(book=make_book(title="Активная книга")),
        reader=reader,
        issued_at=now - timedelta(days=1),
        due_date=local_today + timedelta(days=5),
    )
    overdue_loan = make_loan(
        copy=make_book_copy(book=make_book(title="Просроченная книга")),
        reader=reader,
        issued_at=now - timedelta(days=10),
        due_date=local_today - timedelta(days=1),
    )
    returned_loan = make_loan(
        copy=make_book_copy(book=make_book(title="Возвращённая книга")),
        reader=reader,
        issued_at=now - timedelta(days=8),
        due_date=local_today,
        status=Loan.Status.RETURNED,
        closed_at=now - timedelta(days=1),
    )
    assert active_loan.pk and overdue_loan.pk and returned_loan.pk and other_loan.pk

    client = _login_client("reader_one")
    response = client.get("/account/", secure=True)
    assert response.status_code == 200
    html = response.content.decode()
    for title in ("Активная книга", "Просроченная книга", "Возвращённая книга"):
        assert title in html
    assert "Чужая книга" not in html
    assert "reader_one" in html
    assert "Просрочен" in html
    assert "Возвращён" in html
    assert "Vary" in response.headers and "HX-Request" in response.headers["Vary"]

    # Query params cannot switch reader or return another reader's loans.
    spoofed = client.get(
        f"/account/loans/?reader_id={other.pk}&loan_id={other_loan.pk}",
        secure=True,
    )
    assert spoofed.status_code == 200
    spoofed_html = spoofed.content.decode()
    assert "Чужая книга" not in spoofed_html
    assert "Активная книга" in spoofed_html

    # HTMX returns only the loans partial with Vary: HX-Request.
    partial = client.get("/account/loans/", secure=True, HTTP_HX_REQUEST="true")
    assert partial.status_code == 200
    partial_html = partial.content.decode()
    assert 'id="account-content"' in partial_html
    assert "<html" not in partial_html.lower()
    assert "Активная книга" in partial_html
    assert "Чужая книга" not in partial_html
    assert "HX-Request" in partial.headers["Vary"]

    full = client.get("/account/loans/", secure=True)
    assert full.status_code == 200
    assert "<html" in full.content.decode().lower()
    assert "HX-Request" in full.headers["Vary"]

    # No detail endpoint leaks foreign loan IDs.
    foreign = client.get(f"/account/loans/{other_loan.pk}/", secure=True)
    assert foreign.status_code == 404

    # Second reader sees only their own loan.
    other_client = _login_client("reader_two")
    other_html = other_client.get("/account/", secure=True).content.decode()
    assert "Чужая книга" in other_html
    assert "Активная книга" not in other_html
    assert "Просроченная книга" not in other_html


@pytest.mark.django_db
def test_cabinet_empty_state_and_data_unavailable_state(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    make_user(username="empty_reader", password=VALID_PASSWORD)
    client = _login_client("empty_reader")
    empty = client.get("/account/", secure=True)
    assert empty.status_code == 200
    assert "Займов пока нет" in empty.content.decode()

    def boom(reader_id: int) -> list[object]:
        del reader_id
        raise RuntimeError("loans storage unavailable")

    monkeypatch.setattr("web.account_views.own_loans", boom)
    failed = client.get("/account/", secure=True)
    assert failed.status_code == 200
    html = failed.content.decode()
    assert "Не удалось загрузить займы" in html
    assert "Повторить" in html
    assert "В каталог" in html
    assert "RuntimeError" not in html
    assert "traceback" not in html.lower()
    partial = client.get("/account/loans/", secure=True, HTTP_HX_REQUEST="true")
    assert partial.status_code == 200
    assert "Не удалось загрузить займы" in partial.content.decode()
    assert "Повторить" in partial.content.decode()


@pytest.mark.django_db
def test_cabinet_access_requires_valid_jwt_and_current_active_user(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="reader_one", password=VALID_PASSWORD)
    admin = make_user(username="admin", role="admin")
    make_loan(
        copy=make_book_copy(book=make_book(title="Секретная книга")),
        reader=reader,
    )
    anonymous = secure_client()
    anon = anonymous.get("/account/", secure=True, follow=True)
    assert anon.redirect_chain[-1][0] == "/auth/login/"
    assert "Секретная книга" not in anon.content.decode()

    client = _login_client("reader_one")
    assert client.get("/account/", secure=True).status_code == 200
    DjangoUserAccessService().deactivate_user(admin, int(reader.pk), correlation_id=uuid4())
    forced = client.get("/account/", secure=True, follow=True)
    assert forced.redirect_chain[-1][0] == "/auth/login/"
    assert FORCED_SESSION_MESSAGE in forced.content.decode()
    assert "Секретная книга" not in forced.content.decode()
    assert User.objects.get(pk=reader.pk).is_active is False
    assert Loan.objects.filter(reader=reader).count() == 1


@pytest.mark.django_db
def test_cleanup_auth_state_strict_24h_boundaries_idempotent_and_preserves_domain(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    fixed_now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
    threshold = fixed_now - timedelta(hours=24)
    user = make_user(username="cleanup_reader", role="reader")
    admin = make_user(username="cleanup_admin", role="admin")
    loan = make_loan(reader=user)
    audit = AuditEvent.objects.create(
        actor=user,
        action="user.registered",
        entity_type="user",
        entity_id=int(user.pk),
        correlation_id=uuid4(),
        payload={},
    )

    def make_session(absolute: datetime) -> RefreshSession:
        created = absolute - timedelta(hours=8)
        refresh = absolute - timedelta(minutes=30)
        if refresh < created:
            refresh = created
        if refresh > absolute:
            refresh = absolute
        return RefreshSession.objects.create(
            user=user,
            generation=1,
            created_at=created,
            refresh_expires_at=refresh,
            absolute_expires_at=absolute,
        )

    old_session = make_session(threshold - timedelta(seconds=1))
    boundary_session = make_session(threshold)
    recent_session = make_session(fixed_now)

    def make_code(expires: datetime, user_obj: User = user) -> RecoveryCode:
        return RecoveryCode.objects.create(
            user=user_obj,
            issued_by=admin,
            code_hash=f"hash-{uuid4().hex}",
            created_at=expires - timedelta(minutes=15),
            expires_at=expires,
            consumed_at=expires - timedelta(minutes=10),
        )

    old_code = make_code(threshold - timedelta(seconds=1))
    boundary_code = make_code(threshold)
    recent_code = make_code(threshold + timedelta(seconds=1))

    out = StringIO()
    call_command("cleanup_auth_state", now=fixed_now.isoformat(), stdout=out)
    output = out.getvalue()
    assert "refresh_sessions=1" in output
    assert "recovery_codes=1" in output
    assert not RefreshSession.objects.filter(pk=old_session.pk).exists()
    assert RefreshSession.objects.filter(pk=boundary_session.pk).exists()
    assert RefreshSession.objects.filter(pk=recent_session.pk).exists()
    assert not RecoveryCode.objects.filter(pk=old_code.pk).exists()
    assert RecoveryCode.objects.filter(pk=boundary_code.pk).exists()
    assert RecoveryCode.objects.filter(pk=recent_code.pk).exists()
    assert User.objects.filter(pk=user.pk).exists()
    assert AuditEvent.objects.filter(pk=audit.pk).exists()
    assert Loan.objects.filter(pk=loan.pk).exists()
    assert BookCopy.objects.filter(pk=loan.copy_id).exists()

    # Second run is safe and deletes nothing more.
    out2 = StringIO()
    call_command("cleanup_auth_state", now=fixed_now.isoformat(), stdout=out2)
    assert "refresh_sessions=0 recovery_codes=0" in out2.getvalue()
    assert RefreshSession.objects.filter(pk=boundary_session.pk).exists()
    assert RecoveryCode.objects.filter(pk=boundary_code.pk).exists()
    assert AuditEvent.objects.filter(pk=audit.pk).exists()
