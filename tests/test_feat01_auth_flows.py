# ruff: noqa: RUF001
from __future__ import annotations

from typing import Any

import pytest

from accounts.access import FORCED_SESSION_MESSAGE, GENERIC_LOGIN_FAILED, LOGOUT_MESSAGE
from accounts.cookies import (
    ACCESS_COOKIE_NAME,
    ACCESS_COOKIE_PATH,
    REFRESH_COOKIE_NAME,
    REFRESH_COOKIE_PATH,
)
from accounts.models import RefreshSession, User, UserRole
from accounts.services import register_user
from audit.models import AuditEvent
from tests.factories import make_user
from tests.feat01.failing import FailingAuditRecorder
from tests.feat01.helpers import (
    BLOCKED_COMMON_PASSWORD,
    JWT_TEST_SECRET,
    VALID_PASSWORD,
    VALID_REGISTRATION,
    configure_auth_settings,
    extract_csrf,
    fetch_csrf,
    secure_client,
)

pytestmark = pytest.mark.integration


@pytest.mark.django_db
def test_registration_creates_reader_hashed_password_and_single_audit(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    client = secure_client()
    token = fetch_csrf(client, "/auth/register/")
    response = client.post(
        "/auth/register/",
        {
            **VALID_REGISTRATION,
            "username": "  New_Reader  ",
            "csrfmiddlewaretoken": token,
            "is_staff": "true",
            "is_superuser": "true",
            "role": "admin",
        },
        secure=True,
    )
    assert response.status_code == 302
    assert response["Location"] == "/auth/login/"
    user = User.objects.get(username="New_Reader")
    assert user.check_password(VALID_PASSWORD)
    assert user.password.startswith("argon2")
    assert VALID_PASSWORD not in user.password
    assert user.is_active is True
    assert user.is_staff is False
    assert user.is_superuser is False
    assert user.groups.count() == 0
    assert user.user_permissions.count() == 0
    assert UserRole.objects.get(pk=user.pk).role == "reader"
    event = AuditEvent.objects.get(action="user.registered")
    assert event.actor_id == user.pk
    assert event.entity_type == "user"
    assert event.entity_id == user.pk
    assert event.payload == {}
    assert AuditEvent.objects.count() == 1
    assert user.check_password(VALID_PASSWORD)
    assert not user.check_password("wrong-password-value")


@pytest.mark.django_db
def test_registration_duplicate_case_insensitive_and_invalid_input_create_nothing(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    first = register_user(
        username="Alice",
        first_name="Анна",
        last_name="Соколова",
        faculty="Факультет",
        group="Группа",
        password=VALID_PASSWORD,
    )
    client = secure_client()
    token = fetch_csrf(client, "/auth/register/")
    duplicate = client.post(
        "/auth/register/",
        {
            **VALID_REGISTRATION,
            "username": "  ALICE ",
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert duplicate.status_code == 200
    assert "уже занято" in duplicate.content.decode()
    assert User.objects.count() == 1
    assert UserRole.objects.count() == 1
    assert AuditEvent.objects.filter(action="user.registered").count() == 1
    assert first.pk is not None

    # Password policy boundaries and no password echo after an error.
    for bad_password in ("a" * 14, "a" * 129, BLOCKED_COMMON_PASSWORD):
        token = fetch_csrf(client, "/auth/register/")
        data = {
            **VALID_REGISTRATION,
            "username": "another_reader",
            "password": bad_password,
            "confirm_password": bad_password,
            "csrfmiddlewaretoken": token,
        }
        response = client.post("/auth/register/", data, secure=True)
        assert response.status_code == 200
        html = response.content.decode()
        if bad_password:
            assert bad_password not in html
        assert 'value="another_reader"' in html
        assert User.objects.filter(username="another_reader").exists() is False

    token = fetch_csrf(client, "/auth/register/")
    mismatch = client.post(
        "/auth/register/",
        {
            **VALID_REGISTRATION,
            "username": "mismatch_reader",
            "password": VALID_PASSWORD,
            "confirm_password": VALID_PASSWORD + "x",
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert mismatch.status_code == 200
    assert "Пароли не совпадают" in mismatch.content.decode()
    assert VALID_PASSWORD not in mismatch.content.decode()
    assert User.objects.filter(username="mismatch_reader").exists() is False

    # 15 and 128 characters with Unicode and spaces are accepted.
    for index, password in enumerate(
        ("a" * 15, "a" * 128, "пароль с пробелами 🔐 2026"),
    ):
        username = f"boundary_reader_{index}"
        token = fetch_csrf(client, "/auth/register/")
        response = client.post(
            "/auth/register/",
            {
                **VALID_REGISTRATION,
                "username": username,
                "password": password,
                "confirm_password": password,
                "csrfmiddlewaretoken": token,
            },
            secure=True,
        )
        assert response.status_code == 302
        created = User.objects.get(username=username)
        assert created.check_password(password)


@pytest.mark.django_db
def test_registration_audit_failure_rolls_back_user_role(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    failing = FailingAuditRecorder()
    with pytest.raises(RuntimeError):
        register_user(
            username="rollback_reader",
            first_name="Анна",
            last_name="Соколова",
            faculty="Факультет",
            group="Группа",
            password=VALID_PASSWORD,
            recorder=failing,
        )
    assert failing.calls == 1
    assert not User.objects.filter(username="rollback_reader").exists()
    assert UserRole.objects.count() == 0
    assert AuditEvent.objects.count() == 0


@pytest.mark.django_db
def test_login_success_sets_cookies_rotates_csrf_and_failure_is_generic(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    make_user(username="Alice", password=VALID_PASSWORD)
    inactive = make_user(username="inactive_reader", password=VALID_PASSWORD, is_active=False)
    assert inactive.pk is not None
    client = secure_client()
    initial_token = fetch_csrf(client, "/auth/login/")
    initial_csrf_cookie = client.cookies["__Host-library_csrf"].value

    wrong = client.post(
        "/auth/login/",
        {
            "username": "alice",
            "password": "wrong-password-value",
            "csrfmiddlewaretoken": initial_token,
        },
        secure=True,
    )
    assert wrong.status_code == 200
    assert GENERIC_LOGIN_FAILED in wrong.content.decode()
    assert ACCESS_COOKIE_NAME not in wrong.cookies
    assert REFRESH_COOKIE_NAME not in wrong.cookies

    inactive_response = client.post(
        "/auth/login/",
        {
            "username": "inactive_reader",
            "password": VALID_PASSWORD,
            "csrfmiddlewaretoken": fetch_csrf(client, "/auth/login/"),
        },
        secure=True,
    )
    assert inactive_response.status_code == 200
    assert GENERIC_LOGIN_FAILED in inactive_response.content.decode()
    assert ACCESS_COOKIE_NAME not in inactive_response.cookies
    assert REFRESH_COOKIE_NAME not in inactive_response.cookies
    assert AuditEvent.objects.count() == 0

    token = fetch_csrf(client, "/auth/login/")
    success = client.post(
        "/auth/login/",
        {"username": "ALICE", "password": VALID_PASSWORD, "csrfmiddlewaretoken": token},
        secure=True,
    )
    assert success.status_code == 302
    assert success["Location"] == "/account/"
    access = success.cookies[ACCESS_COOKIE_NAME]
    refresh = success.cookies[REFRESH_COOKIE_NAME]
    assert access["path"] == ACCESS_COOKIE_PATH
    assert refresh["path"] == REFRESH_COOKIE_PATH
    for morsel in (access, refresh):
        assert morsel["httponly"] is True
        assert morsel["secure"] is True
        assert morsel["samesite"] == "Lax"
        assert not morsel["domain"]
    assert 0 < int(access["max-age"]) <= 300
    assert 0 < int(refresh["max-age"]) <= 1800
    assert "access_token" not in success.content.decode()
    new_csrf_cookie = success.cookies["__Host-library_csrf"].value
    assert new_csrf_cookie
    assert new_csrf_cookie != initial_csrf_cookie
    assert AuditEvent.objects.count() == 0

    page = client.get("/account/", secure=True)
    assert page.status_code == 200
    assert "Alice" in page.content.decode()


@pytest.mark.django_db
def test_login_and_register_csrf_required_and_rate_limited_before_view(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    from accounts.rate_limit import FakeRateLimiter, RateLimitConfig

    limiter = FakeRateLimiter(
        RateLimitConfig(
            login_pair_limit=5,
            login_ip_limit=20,
            login_username_limit=15,
            registration_ip_limit=1,
        )
    )
    configure_auth_settings(settings, monkeypatch, tmp_path, limiter=limiter)
    make_user(username="Alice", password=VALID_PASSWORD)
    client = secure_client(enforce_csrf_checks=True)
    fetch_csrf(client, "/auth/login/")
    bad_csrf = client.post(
        "/auth/login/",
        {"username": "alice", "password": VALID_PASSWORD},
        secure=True,
    )
    assert bad_csrf.status_code == 403
    assert ACCESS_COOKIE_NAME not in bad_csrf.cookies
    assert RefreshSession.objects.count() == 0

    register_page = client.get("/auth/register/", secure=True)
    register_token = extract_csrf(register_page.content.decode())
    invalid_registration = client.post(
        "/auth/register/",
        {
            **VALID_REGISTRATION,
            "csrfmiddlewaretoken": register_token,
            "username": "x",
            "password": "short",
            "confirm_password": "short",
        },
        secure=True,
    )
    assert invalid_registration.status_code == 200
    assert not User.objects.filter(username="x").exists()
    # Registration attempt quota is 1: the next POST is 429 before CSRF/view.
    limited = client.post(
        "/auth/register/",
        {**VALID_REGISTRATION, "username": "second_reader"},
        secure=True,
    )
    assert limited.status_code == 429
    assert limited["Retry-After"] == "3600"
    assert not User.objects.filter(username="second_reader").exists()


@pytest.mark.django_db
def test_refresh_rotation_replay_csrf_and_independent_sessions(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    make_user(username="Alice", password=VALID_PASSWORD)
    client = secure_client(enforce_csrf_checks=True)
    login_token = fetch_csrf(client, "/auth/login/")
    login = client.post(
        "/auth/login/",
        {"username": "Alice", "password": VALID_PASSWORD, "csrfmiddlewaretoken": login_token},
        secure=True,
    )
    assert login.status_code == 302
    first_refresh = login.cookies[REFRESH_COOKIE_NAME].value

    # CSRF is required for refresh and does not rotate tokens or consume state.
    no_csrf = client.post("/auth/session/refresh/", {}, secure=True)
    assert no_csrf.status_code == 403
    assert RefreshSession.objects.get().generation == 1

    csrf_token = fetch_csrf(client, "/auth/login/")
    refreshed = client.post(
        "/auth/session/refresh/",
        {"csrfmiddlewaretoken": csrf_token},
        secure=True,
    )
    assert refreshed.status_code == 200
    rotated_refresh = refreshed.cookies[REFRESH_COOKIE_NAME].value
    assert rotated_refresh != first_refresh
    assert REFRESH_COOKIE_NAME in refreshed.cookies
    assert ACCESS_COOKIE_NAME in refreshed.cookies
    session = RefreshSession.objects.get()
    assert session.generation == 2

    # Old access from the same active session is still valid after rotation.
    assert client.get("/account/", secure=True).status_code == 200

    # Replaying the previous-generation refresh rejects and revokes the session.
    replayer = secure_client(enforce_csrf_checks=True)
    replay_csrf = fetch_csrf(replayer, "/auth/login/")
    replayer.cookies[REFRESH_COOKIE_NAME] = first_refresh
    replay = replayer.post(
        "/auth/session/refresh/",
        {"csrfmiddlewaretoken": replay_csrf},
        secure=True,
    )
    assert replay.status_code == 401
    session.refresh_from_db()
    assert session.revoked_at is not None
    assert session.revoked_reason == RefreshSession.RevokedReason.REPLAY
    # Both rotated tokens are now rejected.
    assert client.get("/account/", secure=True).status_code == 302
    new_refresh = client.post(
        "/auth/session/refresh/",
        {"csrfmiddlewaretoken": csrf_token},
        secure=True,
    )
    assert new_refresh.status_code == 401
    assert AuditEvent.objects.count() == 0


@pytest.mark.django_db
def test_logout_with_expired_access_works_and_other_login_survives(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    from tests.feat01.helpers import jwt_claims_expired_token

    configure_auth_settings(settings, monkeypatch, tmp_path)
    user = make_user(username="Alice", password=VALID_PASSWORD)
    first = secure_client()
    second = secure_client()
    for client in (first, second):
        token = fetch_csrf(client, "/auth/login/")
        response = client.post(
            "/auth/login/",
            {"username": "Alice", "password": VALID_PASSWORD, "csrfmiddlewaretoken": token},
            secure=True,
        )
        assert response.status_code == 302

    session = RefreshSession.objects.filter(user=user).order_by("created_at").first()
    assert session is not None
    expired_access = jwt_claims_expired_token(
        JWT_TEST_SECRET,
        user_id=int(user.pk),
        sid=str(session.id),
        ver=user.auth_version,
    )
    first.cookies[ACCESS_COOKIE_NAME] = expired_access
    csrf = fetch_csrf(first, "/auth/login/")
    logout = first.post(
        "/auth/session/logout/",
        {"csrfmiddlewaretoken": csrf},
        secure=True,
    )
    assert logout.status_code == 302
    assert logout["Location"] == "/auth/login/"
    assert logout.cookies[ACCESS_COOKIE_NAME]["max-age"] == 0
    assert logout.cookies[ACCESS_COOKIE_NAME]["path"] == ACCESS_COOKIE_PATH
    assert logout.cookies[REFRESH_COOKIE_NAME]["max-age"] == 0
    assert logout.cookies[REFRESH_COOKIE_NAME]["path"] == REFRESH_COOKIE_PATH
    assert (
        RefreshSession.objects.filter(revoked_reason=RefreshSession.RevokedReason.LOGOUT).count()
        == 1
    )
    # The flash message is persisted in the session for the next GET.
    followed = first.get("/auth/login/", secure=True)
    assert followed.status_code == 200
    assert LOGOUT_MESSAGE in followed.content.decode()
    # Second independent login still works after first logged out.
    assert second.get("/account/", secure=True).status_code == 200
    assert AuditEvent.objects.count() == 0

    # Logout requires CSRF.
    strict = secure_client(enforce_csrf_checks=True)
    strict_token = fetch_csrf(strict, "/auth/login/")
    login = strict.post(
        "/auth/login/",
        {"username": "Alice", "password": VALID_PASSWORD, "csrfmiddlewaretoken": strict_token},
        secure=True,
    )
    assert login.status_code == 302
    assert strict.post("/auth/session/logout/", {}, secure=True).status_code == 403
    assert (
        RefreshSession.objects.filter(
            user=user, revoked_reason=RefreshSession.RevokedReason.LOGOUT
        ).count()
        == 1
    )


@pytest.mark.django_db
def test_invalid_or_revoked_access_redirects_with_generic_forced_message(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path)
    client = secure_client()
    client.cookies[ACCESS_COOKIE_NAME] = "forged-token-value"
    response = client.get("/account/", secure=True, follow=True)
    assert response.status_code == 200
    assert response.redirect_chain[-1][0] == "/auth/login/"
    assert FORCED_SESSION_MESSAGE in response.content.decode()

    anonymous = secure_client()
    anon = anonymous.get("/account/", secure=True, follow=True)
    assert anon.redirect_chain[-1][0] == "/auth/login/"
    assert "Войдите, чтобы открыть личный кабинет." in anon.content.decode()
