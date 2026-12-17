from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from django.contrib.auth import SESSION_KEY
from django.contrib.auth.models import Permission
from django.contrib.sessions.models import Session

import accounts.views
from accounts.access import GENERIC_LOGIN_FAILED
from accounts.admin_site import (
    ADMIN_AUTH_VERSION_SESSION_KEY,
    ADMIN_SESSION_AGE_SECONDS,
    ADMIN_SESSION_COOKIE_NAME,
    ADMIN_SESSION_COOKIE_PATH,
    resolve_admin_staff_user,
    role_for_user_id,
)
from accounts.cookies import ACCESS_COOKIE_NAME, REFRESH_COOKIE_NAME
from accounts.errors import RateLimiterUnavailable
from accounts.identity import LocalIdentityAdapter
from accounts.models import RefreshSession, User, UserRole
from accounts.rate_limit import FakeRateLimiter, RateLimitConfig
from accounts.services import (
    DjangoUserAccessService,
    issue_recovery_code,
    redeem_recovery_code,
)
from audit.models import AuditEvent
from tests.factories import make_user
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
    setup_staff_env,
)
from tests.feat04.staff_helper import staff_env as _staff_env_fixture

_ = accounts.views
_ = _staff_env_fixture

pytestmark = pytest.mark.integration


def test_registrations_and_admin_config_are_on_default_admin_site() -> None:
    from django.contrib import admin
    from django.contrib.auth.models import Group
    from unfold.sites import UnfoldAdminSite  # pyright: ignore[reportMissingTypeStubs]

    from accounts.admin_config import ProtectedAdminConfig
    from accounts.admin_site import ProtectedAdminSite
    from accounts.models import RecoveryCode, RefreshSession, UserRole

    assert ProtectedAdminConfig.default_site == "accounts.admin_site.ProtectedAdminSite"
    assert admin.site.is_registered(User)
    assert admin.site.is_registered(UserRole)
    assert admin.site.is_registered(RefreshSession)
    assert admin.site.is_registered(RecoveryCode)
    assert not admin.site.is_registered(Group)
    assert "delete_selected" not in admin.site._actions
    assert issubclass(ProtectedAdminSite, UnfoldAdminSite)


@pytest.mark.django_db
def test_admin_login_uses_identity_port_sets_cookie_contract_and_no_jwt(
    staff_env: Any,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin_user = make_admin("admin_cookie")
    calls: list[str] = []
    real_adapter = LocalIdentityAdapter()

    class SpyIdentityAdapter:
        def authenticate(self, *, username: str, password: str) -> User | None:
            calls.append(username)
            return real_adapter.authenticate(username=username, password=password)

    monkeypatch.setattr("accounts.admin_site.get_identity_adapter", lambda: SpyIdentityAdapter())

    def fail_token_service(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise AssertionError("Admin login must not call TokenService/JWT issuance")

    monkeypatch.setattr("accounts.runtime.get_token_service", fail_token_service)
    monkeypatch.setattr("accounts.admin_site.get_token_service", fail_token_service, raising=False)
    monkeypatch.setattr(
        "accounts.tokens.JwtTokenService.issue_session",
        fail_token_service,
    )

    client = secure_client(enforce_csrf_checks=True)
    token = fetch_csrf(client, "/admin/login/")
    response = client.post(
        "/admin/login/",
        {
            "username": "ADMIN_COOKIE",
            "password": VALID_PASSWORD,
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert response.status_code == 302
    assert response["Location"] == "/admin/"
    assert calls == ["ADMIN_COOKIE"]
    assert ADMIN_SESSION_COOKIE_NAME in response.cookies
    morsel = response.cookies[ADMIN_SESSION_COOKIE_NAME]
    assert morsel["path"] == ADMIN_SESSION_COOKIE_PATH == "/admin/"
    assert morsel["httponly"] is True
    assert morsel["secure"] is True
    assert morsel["samesite"] == "Lax"
    assert not morsel["domain"]
    assert 0 < int(morsel["max-age"]) <= ADMIN_SESSION_AGE_SECONDS
    assert int(response.cookies[ADMIN_SESSION_COOKIE_NAME]["max-age"]) == 28800
    assert ACCESS_COOKIE_NAME not in response.cookies
    assert REFRESH_COOKIE_NAME not in response.cookies
    assert RefreshSession.objects.count() == 0
    assert AuditEvent.objects.count() == 0
    assert client.session[SESSION_KEY] == str(admin_user.pk)
    assert client.session[ADMIN_AUTH_VERSION_SESSION_KEY] == admin_user.auth_version

    page = client.get("/admin/", secure=True)
    assert page.status_code == 200
    assert ADMIN_SESSION_COOKIE_NAME in page.cookies
    refreshed = page.cookies[ADMIN_SESSION_COOKIE_NAME]
    assert refreshed["path"] == "/admin/"
    assert int(refreshed["max-age"]) == 28800
    assert ADMIN_SESSION_COOKIE_NAME not in response.content.decode()
    assert "Панель управления" in page.content.decode()
    # Rolling cookie is re-issued on protected admin requests.
    assert int(refreshed["max-age"]) == ADMIN_SESSION_AGE_SECONDS


@pytest.mark.django_db
def test_admin_login_generic_failure_never_creates_session(
    staff_env: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_admin("admin_fail")
    make_user(
        username="reader_staff",
        role="reader",
        is_staff=True,
        password=VALID_PASSWORD,
    )
    make_user(
        username="staff_no_role",
        role=None,
        is_staff=True,
        password=VALID_PASSWORD,
    )
    make_user(
        username="librarian_no_staff",
        role="librarian",
        is_staff=False,
        password=VALID_PASSWORD,
    )
    make_user(
        username="inactive_admin",
        role="admin",
        is_staff=True,
        is_active=False,
        password=VALID_PASSWORD,
    )
    cases = [
        ("admin_fail", "wrong-password-value"),
        ("missing_user", VALID_PASSWORD),
        ("reader_staff", VALID_PASSWORD),
        ("staff_no_role", VALID_PASSWORD),
        ("librarian_no_staff", VALID_PASSWORD),
        ("inactive_admin", VALID_PASSWORD),
    ]
    for username, password in cases:
        client = secure_client()
        token = fetch_csrf(client, "/admin/login/")
        response = client.post(
            "/admin/login/",
            {
                "username": username,
                "password": password,
                "csrfmiddlewaretoken": token,
            },
            secure=True,
        )
        assert response.status_code == 200
        html = response.content.decode()
        assert GENERIC_LOGIN_FAILED in html
        assert ADMIN_SESSION_COOKIE_NAME not in response.cookies
        assert ADMIN_SESSION_COOKIE_NAME not in client.cookies
        assert ACCESS_COOKIE_NAME not in response.cookies
        assert REFRESH_COOKIE_NAME not in response.cookies
        assert client.get("/admin/", secure=True).status_code == 302
    assert RefreshSession.objects.count() == 0
    assert AuditEvent.objects.count() == 0


@pytest.mark.django_db
def test_admin_login_429_retry_after_and_503_fail_closed_without_session(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    limiter = FakeRateLimiter(
        RateLimitConfig(
            login_pair_limit=1,
            login_ip_limit=100,
            login_username_limit=100,
        )
    )
    setup_staff_env(settings, monkeypatch, tmp_path, limiter=limiter)
    make_admin("admin_limited")
    client = secure_client()
    token = fetch_csrf(client, "/admin/login/")
    first = client.post(
        "/admin/login/",
        {
            "username": "admin_limited",
            "password": "wrong-password-value",
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert first.status_code == 200
    second = client.post(
        "/admin/login/",
        {
            "username": "admin_limited",
            "password": VALID_PASSWORD,
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert second.status_code == 429
    assert second["Retry-After"] == "900"
    assert ADMIN_SESSION_COOKIE_NAME not in second.cookies
    assert ADMIN_SESSION_COOKIE_NAME not in client.cookies
    assert client.get("/admin/", secure=True).status_code == 302
    assert RefreshSession.objects.count() == 0

    # Limiter outage -> 503 before credentials, no admin session.
    setup_staff_env(settings, monkeypatch, tmp_path)
    make_admin("admin_down")
    identity_calls: list[str] = []

    def forbidden_adapter(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        identity_calls.append("called")
        return LocalIdentityAdapter()

    class DownLimiter:
        def hit_login(self, *, ip: str, username: str) -> Any:
            del ip, username
            raise RateLimiterUnavailable("valkey down")

        def hit_registration(self, *, ip: str) -> Any:
            del ip
            raise RateLimiterUnavailable("valkey down")

        def hit_recovery(self, *, ip: str) -> Any:
            del ip
            raise RateLimiterUnavailable("valkey down")

    monkeypatch.setattr("accounts.admin_site.get_identity_adapter", forbidden_adapter)
    monkeypatch.setattr("accounts.middleware.get_rate_limiter", lambda: DownLimiter())
    down_client = secure_client()
    down_token = fetch_csrf(down_client, "/admin/login/")
    down = down_client.post(
        "/admin/login/",
        {
            "username": "admin_down",
            "password": VALID_PASSWORD,
            "csrfmiddlewaretoken": down_token,
        },
        secure=True,
    )
    assert down.status_code == 503
    assert "Сервис временно недоступен" in down.content.decode()
    assert identity_calls == []
    assert ADMIN_SESSION_COOKIE_NAME not in down.cookies
    assert down_client.get("/admin/", secure=True).status_code == 302
    assert RefreshSession.objects.count() == 0

    # Direct POST without the middleware marker fails closed before credentials.
    settings.MIDDLEWARE = [
        middleware
        for middleware in settings.MIDDLEWARE
        if "AuthAttemptRateLimitMiddleware" not in middleware
    ]
    direct_client = secure_client()
    direct_token = fetch_csrf(direct_client, "/admin/login/")
    direct = direct_client.post(
        "/admin/login/",
        {
            "username": "admin_down",
            "password": VALID_PASSWORD,
            "csrfmiddlewaretoken": direct_token,
        },
        secure=True,
    )
    assert direct.status_code == 503
    assert identity_calls == []
    assert ADMIN_SESSION_COOKIE_NAME not in direct.cookies
    assert direct_client.get("/admin/", secure=True).status_code == 302
    assert RefreshSession.objects.count() == 0


@pytest.mark.django_db
def test_admin_login_csrf_required_and_invalid_csrf_spends_attempt_before_view(
    staff_env: Any,
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    del staff_env
    make_admin("admin_csrf")
    small = FakeRateLimiter(RateLimitConfig(login_pair_limit=1))
    monkeypatch.setattr("accounts.middleware.get_rate_limiter", lambda: small)
    client = secure_client(enforce_csrf_checks=True)
    token = fetch_csrf(client, "/admin/login/")
    no_csrf = client.post(
        "/admin/login/",
        {"username": "admin_csrf", "password": VALID_PASSWORD},
        secure=True,
    )
    assert no_csrf.status_code == 403
    assert ADMIN_SESSION_COOKIE_NAME not in no_csrf.cookies
    assert RefreshSession.objects.count() == 0
    # Invalid CSRF was counted by middleware before CSRF middleware rejected it:
    # with pair limit 1 the next otherwise-valid POST is rate-limited.
    limited = client.post(
        "/admin/login/",
        {
            "username": "admin_csrf",
            "password": VALID_PASSWORD,
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert limited.status_code == 429
    assert limited["Retry-After"].isdigit()
    assert ADMIN_SESSION_COOKIE_NAME not in limited.cookies
    assert settings.SESSION_COOKIE_NAME == ADMIN_SESSION_COOKIE_NAME


@pytest.mark.django_db
def test_admin_login_safe_next_and_post_logout_csrf(staff_env: Any) -> None:
    admin_user = make_admin("admin_next")
    client = secure_client(enforce_csrf_checks=True)
    token = fetch_csrf(client, "/admin/login/")
    response = client.post(
        "/admin/login/",
        {
            "username": "admin_next",
            "password": VALID_PASSWORD,
            "csrfmiddlewaretoken": token,
            "next": "/admin/accounts/user/",
        },
        secure=True,
    )
    assert response.status_code == 302
    assert response["Location"] == "/admin/accounts/user/"
    assert client.get("/admin/accounts/user/", secure=True).status_code == 200

    for unsafe in ("https://evil.example/phish", "//evil.example/phish", "/\\evil.example/"):
        other = secure_client()
        token = fetch_csrf(other, "/admin/login/")
        resp = other.post(
            "/admin/login/",
            {
                "username": "admin_next",
                "password": VALID_PASSWORD,
                "csrfmiddlewaretoken": token,
                "next": unsafe,
            },
            secure=True,
        )
        assert resp.status_code == 302
        assert resp["Location"] == "/admin/"

    # GET logout is not allowed; POST requires CSRF.
    assert client.get("/admin/logout/", secure=True).status_code == 405
    page = client.get("/admin/", secure=True)
    csrf = extract_csrf(page.content.decode())
    assert client.post("/admin/logout/", {}, secure=True).status_code == 403
    assert client.get("/admin/", secure=True).status_code == 200
    assert role_for_user_id(int(admin_user.pk)) == "admin"
    logout = client.post(
        "/admin/logout/",
        {"csrfmiddlewaretoken": csrf},
        secure=True,
    )
    assert logout.status_code == 302
    assert logout["Location"] == "/admin/login/"
    assert int(logout.cookies[ADMIN_SESSION_COOKIE_NAME]["max-age"]) == 0
    remaining = client.cookies.get(ADMIN_SESSION_COOKIE_NAME)
    assert remaining is None or remaining.value == ""
    assert client.get("/admin/", secure=True).status_code == 302

    # Safe next on logout, unsafe falls back to admin login.
    other = secure_client()
    login_admin(other, username="admin_next")
    token = admin_csrf(other)
    logout_next = other.post(
        "/admin/logout/",
        {"csrfmiddlewaretoken": token, "next": "/admin/accounts/user/"},
        secure=True,
    )
    assert logout_next.status_code == 302
    assert logout_next["Location"] == "/admin/accounts/user/"
    other2 = secure_client()
    login_admin(other2, username="admin_next")
    token = admin_csrf(other2)
    unsafe_logout = other2.post(
        "/admin/logout/",
        {"csrfmiddlewaretoken": token, "next": "https://evil.example/"},
        secure=True,
    )
    assert unsafe_logout.status_code == 302
    assert unsafe_logout["Location"] == "/admin/login/"


@pytest.mark.django_db
def test_admin_and_jwt_contours_are_isolated_and_logouts_independent(
    staff_env: Any,
) -> None:
    make_admin("admin_contours")
    admin_client = secure_client(enforce_csrf_checks=True)
    login_admin(admin_client, username="admin_contours")
    assert admin_client.get("/admin/", secure=True).status_code == 200

    # Staff session does not authenticate JWT-protected ordinary routes.
    assert admin_client.get("/probe/login/", secure=True).status_code == 302
    assert admin_client.get("/account/", secure=True).status_code == 302

    # JWT login does not create/open a staff session/admin access.
    jwt_client = secure_client(enforce_csrf_checks=True)
    login_csrf = fetch_csrf(jwt_client, "/auth/login/")
    jwt_login = jwt_client.post(
        "/auth/login/",
        {
            "username": "admin_contours",
            "password": VALID_PASSWORD,
            "csrfmiddlewaretoken": login_csrf,
        },
        secure=True,
    )
    assert jwt_login.status_code == 302
    assert ACCESS_COOKIE_NAME in jwt_login.cookies
    assert REFRESH_COOKIE_NAME in jwt_login.cookies
    assert ADMIN_SESSION_COOKIE_NAME not in jwt_login.cookies
    assert jwt_client.get("/account/", secure=True).status_code == 200
    admin_from_jwt = jwt_client.get("/admin/", secure=True)
    assert admin_from_jwt.status_code == 302
    assert "/admin/login/" in admin_from_jwt["Location"]
    assert ADMIN_SESSION_COOKIE_NAME not in admin_from_jwt.cookies
    assert RefreshSession.objects.count() == 1

    # Logout from admin does not revoke the JWT refresh session.
    admin_token = admin_csrf(admin_client)
    admin_logout = admin_client.post(
        "/admin/logout/",
        {"csrfmiddlewaretoken": admin_token},
        secure=True,
    )
    assert admin_logout.status_code == 302
    session = RefreshSession.objects.get()
    assert session.revoked_at is None
    assert jwt_client.get("/account/", secure=True).status_code == 200

    # Logout from JWT does not invalidate an independent admin session.
    second_admin_client = secure_client()
    login_admin(second_admin_client, username="admin_contours")
    assert second_admin_client.get("/admin/", secure=True).status_code == 200
    jwt_csrf = fetch_csrf(jwt_client, "/auth/login/")
    jwt_logout = jwt_client.post(
        "/auth/session/logout/",
        {"csrfmiddlewaretoken": jwt_csrf},
        secure=True,
    )
    assert jwt_logout.status_code == 302
    session.refresh_from_db()
    assert session.revoked_at is not None
    assert session.revoked_reason == RefreshSession.RevokedReason.LOGOUT
    assert second_admin_client.get("/admin/", secure=True).status_code == 200


@pytest.mark.django_db
def test_admin_session_revoked_by_recovery_deactivation_and_not_restored(
    staff_env: Any,
) -> None:
    target_admin = make_admin("admin_revoke")
    actor_admin = make_admin("admin_actor")
    client = secure_client()
    login_admin(client, username="admin_revoke")
    assert client.get("/admin/", secure=True).status_code == 200

    # Recovery changes password and auth_version + invalidates session auth hash.
    issued = issue_recovery_code(actor_admin, int(target_admin.pk))
    new_password = "новый надёжный пароль 2026"
    redeem_recovery_code(issued.code, new_password)
    target_admin.refresh_from_db()
    revoked = client.get("/admin/", secure=True)
    assert revoked.status_code == 302
    assert "/admin/login/" in revoked["Location"]
    assert client.get("/admin/", secure=True).status_code == 302

    # New login with new password works; deactivation revokes the session.
    fresh = secure_client()
    login_admin(fresh, username="admin_revoke", password=new_password)
    assert fresh.get("/admin/", secure=True).status_code == 200
    DjangoUserAccessService().deactivate_user(
        actor_admin,
        int(target_admin.pk),
        correlation_id=uuid4(),
    )
    denied = fresh.get("/admin/", secure=True)
    assert denied.status_code == 302
    assert "/admin/login/" in denied["Location"]

    # Reactivation does not restore the old sessions; a new login is required.
    DjangoUserAccessService().reactivate_user(
        actor_admin,
        int(target_admin.pk),
        correlation_id=uuid4(),
    )
    still_denied = fresh.get("/admin/", secure=True)
    assert still_denied.status_code == 302
    assert "/admin/login/" in still_denied["Location"]
    new_session = secure_client()
    login_admin(new_session, username="admin_revoke", password=new_password)
    assert new_session.get("/admin/", secure=True).status_code == 200


@pytest.mark.django_db
def test_admin_session_checks_role_flag_version_and_password_drift(
    staff_env: Any,
) -> None:
    admin_user = make_admin("admin_drift")
    client = secure_client()
    login_admin(client, username="admin_drift")
    assert client.get("/admin/", secure=True).status_code == 200
    UserRole.objects.filter(pk=admin_user.pk).update(role=UserRole.Role.READER)
    assert client.get("/admin/", secure=True).status_code == 302

    UserRole.objects.filter(pk=admin_user.pk).update(role=UserRole.Role.ADMIN)
    admin_user.refresh_from_db()
    User.objects.filter(pk=admin_user.pk).update(is_staff=False)
    client2 = secure_client()
    login_admin(client2, username="admin_drift")
    assert client2.get("/admin/", secure=True).status_code == 302
    User.objects.filter(pk=admin_user.pk).update(is_staff=True)

    admin_user.refresh_from_db()
    client3 = secure_client()
    login_admin(client3, username="admin_drift")
    assert client3.get("/admin/", secure=True).status_code == 200
    User.objects.filter(pk=admin_user.pk).update(auth_version=admin_user.auth_version + 1)
    assert client3.get("/admin/", secure=True).status_code == 302

    # Password hash drift invalidates standard Django session auth hash.
    admin_user.refresh_from_db()
    client4 = secure_client()
    login_admin(client4, username="admin_drift")
    assert client4.get("/admin/", secure=True).status_code == 200
    admin_user.set_password("другой длинный пароль 2026")
    admin_user.save(update_fields=["password"])
    assert client4.get("/admin/", secure=True).status_code == 302

    # force_login without accepted auth_version is not an admin session.
    client5 = secure_client()
    client5.force_login(admin_user)
    assert client5.get("/admin/", secure=True).status_code == 302
    assert resolve_admin_staff_user  # keep imported helper for clarity


@pytest.mark.django_db
def test_admin_login_race_changed_auth_version_rejected(
    staff_env: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_admin("admin_race")
    base = LocalIdentityAdapter()

    class RacingAdapter:
        def authenticate(self, *, username: str, password: str) -> User | None:
            user = base.authenticate(username=username, password=password)
            if user is not None:
                User.objects.filter(pk=user.pk).update(auth_version=user.auth_version + 1)
            return user

    monkeypatch.setattr("accounts.admin_site.get_identity_adapter", lambda: RacingAdapter())
    client = secure_client()
    token = fetch_csrf(client, "/admin/login/")
    response = client.post(
        "/admin/login/",
        {
            "username": "admin_race",
            "password": VALID_PASSWORD,
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert response.status_code == 200
    assert GENERIC_LOGIN_FAILED in response.content.decode()
    assert ADMIN_SESSION_COOKIE_NAME not in response.cookies
    assert client.get("/admin/", secure=True).status_code == 302


@pytest.mark.django_db
def test_admin_operation_requires_actual_django_permission(
    staff_env: Any,
) -> None:
    admin_user = make_admin("admin_perm_drift")
    target = make_user(username="perm_reader", role="reader")
    client = secure_client()
    login_admin(client, username="admin_perm_drift")
    assert client.get("/admin/accounts/user/", secure=True).status_code == 200
    perm = Permission.objects.get(
        content_type__app_label="accounts",
        content_type__model="userrole",
        codename="change_userrole",
    )
    admin_user.user_permissions.remove(perm)
    token = admin_csrf(client, "/admin/accounts/user/")
    denied = client.post(
        f"/admin/accounts/user/{target.pk}/assign-role/",
        {"role": "librarian", "csrfmiddlewaretoken": token},
        secure=True,
    )
    assert denied.status_code == 403
    assert UserRole.objects.get(pk=target.pk).role == "reader"
    assert UserRole.objects.get(pk=target.pk).role != "librarian"
    assert role_for_user_id(int(admin_user.pk)) == "admin"
    assert Session.objects.count() >= 1
