from __future__ import annotations

import threading
from datetime import timedelta
from typing import Any

import pytest
from django.db import connections
from django.utils import timezone

from accounts.access import GENERIC_LOGIN_FAILED
from accounts.cookies import ACCESS_COOKIE_NAME, REFRESH_COOKIE_NAME
from accounts.errors import (
    InactiveUserError,
    InvalidRecoveryCodeError,
    RateLimiterUnavailable,
)
from accounts.identity import LocalIdentityAdapter
from accounts.models import RecoveryCode, RefreshSession, User
from accounts.rate_limit import FakeRateLimiter, RateLimitConfig
from accounts.services import issue_recovery_code, redeem_recovery_code
from audit.models import AuditEvent
from tests.factories import make_user
from tests.feat01.helpers import (
    VALID_PASSWORD,
    VALID_REGISTRATION,
    configure_auth_settings,
    fetch_csrf,
    secure_client,
)


def test_fake_recovery_bucket_defaults_five_per_fifteen_minutes() -> None:
    config = RateLimitConfig()
    assert config.recovery_ip_limit == 5
    assert config.recovery_ip_window_seconds == 15 * 60
    now = [1000.0]
    limiter = FakeRateLimiter(config, clock=lambda: now[0])
    for _ in range(5):
        assert limiter.hit_recovery(ip="198.51.100.7").allowed is True
    denied = limiter.hit_recovery(ip="198.51.100.7")
    assert denied.allowed is False
    assert denied.retry_after_seconds == 15 * 60
    assert limiter.hit_recovery(ip="198.51.100.8").allowed is True


@pytest.mark.django_db
def test_recovery_post_rate_limited_before_csrf_and_redemption(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    limiter = FakeRateLimiter(RateLimitConfig(recovery_ip_limit=2, recovery_ip_window_seconds=900))
    configure_auth_settings(settings, monkeypatch, tmp_path, limiter=limiter)
    reader = make_user(username="recovery_limited_reader", role="reader", password=VALID_PASSWORD)
    librarian = make_user(username="recovery_limited_librarian", role="librarian")
    issued = issue_recovery_code(librarian, int(reader.pk))
    client = secure_client(enforce_csrf_checks=True)

    # Invalid CSRF still consumes one recovery attempt (pre-CSRF middleware).
    no_csrf = client.post(
        "/auth/recovery/",
        {
            "code": issued.code,
            "password": "новый пароль 2026 года",
            "confirm_password": "новый пароль 2026 года",
        },
        secure=True,
    )
    assert no_csrf.status_code == 403
    issued.recovery_code.refresh_from_db()
    assert issued.recovery_code.consumed_at is None

    csrf = fetch_csrf(client, "/auth/recovery/")
    allowed = client.post(
        "/auth/recovery/",
        {
            "code": "00000000",
            "password": "новый пароль 2026 года",
            "confirm_password": "новый пароль 2026 года",
            "csrfmiddlewaretoken": csrf,
        },
        secure=True,
    )
    assert allowed.status_code == 200

    limited = client.post(
        "/auth/recovery/",
        {
            "code": issued.code,
            "password": "новый пароль 2026 года",
            "confirm_password": "новый пароль 2026 года",
            "csrfmiddlewaretoken": csrf,
        },
        secure=True,
    )
    assert limited.status_code == 429
    assert limited["Retry-After"] == "900"
    reader.refresh_from_db()
    issued.recovery_code.refresh_from_db()
    assert reader.check_password(VALID_PASSWORD)
    assert issued.recovery_code.consumed_at is None


@pytest.mark.django_db
def test_recovery_post_503_when_limiter_unavailable_before_view(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)

    class DownLimiter:
        def hit_login(self, *, ip: str, username: str) -> Any:
            del ip, username
            raise RuntimeError("should not be used")

        def hit_registration(self, *, ip: str) -> Any:
            del ip
            raise RuntimeError("should not be used")

        def hit_recovery(self, *, ip: str) -> Any:
            del ip
            raise RateLimiterUnavailable("down")

    monkeypatch.setattr("accounts.middleware.get_rate_limiter", lambda: DownLimiter())
    client = secure_client()
    response = client.post(
        "/auth/recovery/",
        {
            "code": "00000000",
            "password": "новый пароль 2026 года",
            "confirm_password": "новый пароль 2026 года",
        },
        secure=True,
    )
    assert response.status_code == 503
    assert "новый пароль 2026 года" not in response.content.decode()


@pytest.mark.django_db
def test_login_register_recovery_views_fail_closed_without_middleware_marker(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    settings.MIDDLEWARE = [
        m for m in settings.MIDDLEWARE if "AuthAttemptRateLimitMiddleware" not in m
    ]
    reader = make_user(username="no_marker_reader", role="reader", password=VALID_PASSWORD)
    librarian = make_user(username="no_marker_librarian", role="librarian")
    issued = issue_recovery_code(librarian, int(reader.pk))
    users_before = User.objects.count()
    sessions_before = RefreshSession.objects.count()
    audits_before = AuditEvent.objects.count()
    client = secure_client()

    # GET remains readable without the middleware marker.
    assert client.get("/auth/login/", secure=True).status_code == 200

    login = client.post(
        "/auth/login/",
        {"username": "no_marker_reader", "password": VALID_PASSWORD},
        secure=True,
    )
    assert login.status_code == 503
    assert ACCESS_COOKIE_NAME not in login.cookies
    assert REFRESH_COOKIE_NAME not in login.cookies
    assert RefreshSession.objects.count() == sessions_before

    registration = client.post(
        "/auth/register/",
        {**VALID_REGISTRATION, "username": "unmarked_new_reader"},
        secure=True,
    )
    assert registration.status_code == 503
    assert User.objects.count() == users_before

    recovery = client.post(
        "/auth/recovery/",
        {
            "code": issued.code,
            "password": "новый пароль 2026 года",
            "confirm_password": "новый пароль 2026 года",
        },
        secure=True,
    )
    assert recovery.status_code == 503
    issued.recovery_code.refresh_from_db()
    reader.refresh_from_db()
    assert issued.recovery_code.consumed_at is None
    assert reader.check_password(VALID_PASSWORD)
    assert AuditEvent.objects.count() == audits_before


@pytest.mark.django_db
def test_issue_session_rejects_auth_version_changed_after_password_check(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="race_reader", role="reader", password=VALID_PASSWORD)
    librarian = make_user(username="race_librarian", role="librarian")
    issued = issue_recovery_code(librarian, int(reader.pk))
    stale_user = LocalIdentityAdapter().authenticate(
        username="race_reader", password=VALID_PASSWORD
    )
    assert stale_user is not None
    redeem_recovery_code(issued.code, "новый пароль 2026 года")

    from accounts.runtime import get_token_service

    with pytest.raises(InactiveUserError):
        get_token_service().issue_session(stale_user)
    assert RefreshSession.objects.count() == 0


@pytest.mark.django_db
def test_login_rejects_recovery_race_between_password_check_and_session_issue(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="http_race_reader", role="reader", password=VALID_PASSWORD)
    librarian = make_user(username="http_race_librarian", role="librarian")
    issued = issue_recovery_code(librarian, int(reader.pk))
    base_adapter = LocalIdentityAdapter()

    class RacingIdentityAdapter:
        def authenticate(self, *, username: str, password: str) -> User | None:
            user = base_adapter.authenticate(username=username, password=password)
            if user is not None:
                redeem_recovery_code(issued.code, "новый пароль 2026 года")
            return user

    monkeypatch.setattr("accounts.views.get_identity_adapter", lambda: RacingIdentityAdapter())
    client = secure_client()
    csrf = fetch_csrf(client, "/auth/login/")
    response = client.post(
        "/auth/login/",
        {
            "username": "http_race_reader",
            "password": VALID_PASSWORD,
            "csrfmiddlewaretoken": csrf,
        },
        secure=True,
    )
    assert response.status_code == 200
    assert GENERIC_LOGIN_FAILED in response.content.decode()
    assert ACCESS_COOKIE_NAME not in response.cookies
    assert REFRESH_COOKIE_NAME not in response.cookies
    assert RefreshSession.objects.count() == 0


@pytest.mark.django_db
def test_reissue_never_reuses_previous_code_for_same_user(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="reissue_reader", role="reader")
    librarian = make_user(username="reissue_librarian", role="librarian")
    values = iter([123, 123, 456])

    def next_reissue_random(limit: int) -> int:
        del limit
        return next(values)

    monkeypatch.setattr("accounts.services.secrets.randbelow", next_reissue_random)
    first = issue_recovery_code(librarian, int(reader.pk))
    second = issue_recovery_code(librarian, int(reader.pk))
    assert first.code == "00000123"
    assert second.code == "00000456"
    assert first.code != second.code
    rows = list(RecoveryCode.objects.filter(user=reader))
    assert len(rows) == 2
    assert len({row.code_hash for row in rows}) == 2
    first.recovery_code.refresh_from_db()
    assert first.recovery_code.invalidated_at is not None
    assert second.recovery_code.invalidated_at is None


@pytest.mark.django_db
def test_issue_recovery_code_skips_active_collision_of_another_user(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    first_reader = make_user(username="collision_reader_a", role="reader")
    second_reader = make_user(username="collision_reader_b", role="reader")
    librarian = make_user(username="collision_librarian", role="librarian")
    first_values = iter([777])

    def first_random(limit: int) -> int:
        del limit
        return next(first_values)

    monkeypatch.setattr("accounts.services.secrets.randbelow", first_random)
    first = issue_recovery_code(librarian, int(first_reader.pk))
    assert first.code == "00000777"
    # Another user's active code with the same candidate is skipped.
    collision_values = iter([777, 888])

    def collision_random(limit: int) -> int:
        del limit
        return next(collision_values)

    monkeypatch.setattr("accounts.services.secrets.randbelow", collision_random)
    second = issue_recovery_code(librarian, int(second_reader.pk))
    assert second.code == "00000888"
    assert (
        RecoveryCode.objects.filter(
            consumed_at__isnull=True,
            invalidated_at__isnull=True,
        ).count()
        == 2
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_issue_to_different_users_never_duplicates_active_code(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader_a = make_user(username="concurrent_reader_a", role="reader")
    reader_b = make_user(username="concurrent_reader_b", role="reader")
    librarian = make_user(username="concurrent_librarian", role="librarian")
    local = threading.local()

    def synchronized_randbelow(limit: int) -> int:
        del limit
        count = getattr(local, "count", 0)
        local.count = count + 1
        if count == 0:
            return 12345678
        return 11111111 if threading.current_thread().name == "issue-a" else 22222222

    monkeypatch.setattr("accounts.services.secrets.randbelow", synchronized_randbelow)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def worker(reader_id: int, thread_name: str) -> None:
        try:
            barrier.wait(timeout=10)
            issued = issue_recovery_code(librarian, reader_id)
            with lock:
                outcomes.append(issued.code)
        except BaseException:
            with lock:
                outcomes.append("error")
        finally:
            connections.close_all()

    threads = [
        threading.Thread(target=worker, args=(int(reader_a.pk), "issue-a"), name="issue-a"),
        threading.Thread(target=worker, args=(int(reader_b.pk), "issue-b"), name="issue-b"),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
        assert not thread.is_alive()
    assert "error" not in outcomes
    assert len(outcomes) == 2
    assert len(set(outcomes)) == 2
    active_hashes = list(
        RecoveryCode.objects.filter(
            user_id__in=[reader_a.pk, reader_b.pk],
            consumed_at__isnull=True,
            invalidated_at__isnull=True,
        ).values_list("code_hash", flat=True)
    )
    assert len(active_hashes) == 2
    assert len(set(active_hashes)) == 2


@pytest.mark.django_db
def test_redeem_rechecks_expiry_after_acquiring_locks(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    reader = make_user(username="expiry_reader", role="reader", password=VALID_PASSWORD)
    librarian = make_user(username="expiry_librarian", role="librarian")
    base = timezone.now()
    issued = issue_recovery_code(librarian, int(reader.pk), now=base)
    moments = iter([base + timedelta(seconds=1), base + timedelta(minutes=15)])
    monkeypatch.setattr("accounts.services.timezone.now", lambda: next(moments))
    with pytest.raises(InvalidRecoveryCodeError):
        redeem_recovery_code(issued.code, "новый пароль 2026 года")
    issued.recovery_code.refresh_from_db()
    reader.refresh_from_db()
    assert issued.recovery_code.consumed_at is None
    assert reader.check_password(VALID_PASSWORD)
