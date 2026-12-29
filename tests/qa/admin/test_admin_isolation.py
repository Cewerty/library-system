# ruff: noqa: RUF001
"""Independent QA checks for the isolated Admin contour and RBAC rules (Q3/Q5)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest
from django.contrib import admin
from django.contrib.auth import SESSION_KEY
from django.contrib.auth.models import Group, Permission
from django.contrib.sessions.models import Session
from redis import Redis
from unfold.sites import UnfoldAdminSite  # pyright: ignore[reportMissingTypeStubs]

from accounts.admin_site import (
    ADMIN_AUTH_VERSION_SESSION_KEY,
    ADMIN_SESSION_AGE_SECONDS,
    ADMIN_SESSION_COOKIE_NAME,
    ADMIN_STAFF_ROLES,
    ProtectedAdminSite,
    resolve_admin_staff_user,
    role_for_user_id,
)
from accounts.cookies import ACCESS_COOKIE_NAME, REFRESH_COOKIE_NAME
from accounts.models import RecoveryCode, RefreshSession, User, UserRole
from accounts.rate_limit import RateLimitConfig, ValkeyRateLimiter
from audit.models import AuditEvent
from catalog.models import Author, Book, BookCopy, Category
from circulation.models import Loan
from tests.qa.accounts.helpers import (
    configure_http_auth,
    csrf_token_from_html,
    fetch_csrf,
    secure_client,
)
from tests.qa.fixtures.identities import SYNTHETIC_PASSWORD, QaIdentities

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

CODE_RE = re.compile(r"<code>(\d{8})</code>")


def _unique_ip() -> str:
    value = uuid4().int
    return f"10.{(value >> 16) & 255}.{(value >> 8) & 255}.{value & 255}"


def _raw_valkey(settings: Any) -> Any:
    return Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
        str(settings.VALKEY_URL),
        protocol=2,
        decode_responses=False,
    )


def _cleanup_login_keys(
    client: Any,
    *,
    ip: str,
    usernames: list[str],
) -> None:
    keys = [f"rate:login:ip:{ip}"]
    for username in usernames:
        normalized = username.strip().lower()
        keys.append(f"rate:login:username:{normalized}")
        keys.append(f"rate:login:pair:{ip}:{normalized}")
    client.delete(*keys)


def _admin_login(
    client: Any,
    username: str,
    password: str = SYNTHETIC_PASSWORD,
) -> Any:
    token = fetch_csrf(client, "/admin/login/")
    return client.post(
        "/admin/login/",
        {
            "username": username,
            "password": password,
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )


def _jwt_login(
    client: Any,
    username: str,
    password: str = SYNTHETIC_PASSWORD,
) -> Any:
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


def _page_csrf(client: Any, path: str) -> str:
    response = client.get(path, secure=True)
    assert response.status_code == 200, (path, response.status_code)
    return csrf_token_from_html(response.content.decode())


@pytest.fixture
def real_limiter(settings: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[ValkeyRateLimiter]:
    limiter = ValkeyRateLimiter(
        str(settings.VALKEY_URL),
        RateLimitConfig(
            login_pair_limit=1,
            login_pair_window_seconds=600,
            login_ip_limit=100,
            login_ip_window_seconds=600,
            login_username_limit=100,
            login_username_window_seconds=600,
            redis_timeout_seconds=1.0,
            max_connections=4,
        ),
    )
    configure_http_auth(settings, monkeypatch, limiter=limiter)
    try:
        yield limiter
    finally:
        limiter.close()


def test_unfold_db_backed_admin_session_cookie_contract_and_rolling_expiry(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    qa_identities: QaIdentities,
) -> None:
    configure_http_auth(settings, monkeypatch)
    assert isinstance(admin.site, ProtectedAdminSite)
    assert isinstance(admin.site, UnfoldAdminSite)
    assert settings.SESSION_ENGINE == "django.contrib.sessions.backends.db"
    assert settings.SESSION_COOKIE_NAME == ADMIN_SESSION_COOKIE_NAME
    assert settings.SESSION_COOKIE_PATH == "/admin/"
    assert settings.SESSION_COOKIE_HTTPONLY is True
    assert settings.SESSION_COOKIE_SECURE is True
    assert settings.SESSION_COOKIE_SAMESITE == "Lax"
    assert settings.SESSION_COOKIE_AGE == ADMIN_SESSION_AGE_SECONDS == 8 * 60 * 60
    assert settings.SESSION_SAVE_EVERY_REQUEST is True
    assert settings.SESSION_COOKIE_DOMAIN is None

    client = secure_client(enforce_csrf_checks=True)
    anonymous = client.get("/admin/", secure=True)
    assert anonymous.status_code == 302
    assert "/admin/login/" in anonymous["Location"]

    sessions_before = Session.objects.count()
    response = _admin_login(client, qa_identities.admin.username)
    assert response.status_code == 302
    assert response["Location"] == "/admin/"
    assert ADMIN_SESSION_COOKIE_NAME in response.cookies
    morsel = response.cookies[ADMIN_SESSION_COOKIE_NAME]
    assert morsel["path"] == "/admin/"
    assert morsel["httponly"] is True
    assert morsel["secure"] is True
    assert morsel["samesite"] == "Lax"
    assert not morsel["domain"]
    assert int(morsel["max-age"]) == ADMIN_SESSION_AGE_SECONDS
    assert Session.objects.count() == sessions_before + 1
    session_key = client.cookies[ADMIN_SESSION_COOKIE_NAME].value
    assert Session.objects.filter(session_key=session_key).exists()
    assert client.session[SESSION_KEY] == str(qa_identities.admin.pk)
    assert client.session[ADMIN_AUTH_VERSION_SESSION_KEY] == qa_identities.admin.auth_version
    assert ACCESS_COOKIE_NAME not in response.cookies
    assert REFRESH_COOKIE_NAME not in response.cookies
    assert RefreshSession.objects.count() == 0

    page = client.get("/admin/", secure=True)
    assert page.status_code == 200
    assert "Панель управления" in page.content.decode()
    assert "__Secure-library_admin_session" not in page.content.decode()
    assert ADMIN_SESSION_COOKIE_NAME in page.cookies
    rolling = page.cookies[ADMIN_SESSION_COOKIE_NAME]
    assert rolling["path"] == "/admin/"
    assert int(rolling["max-age"]) == ADMIN_SESSION_AGE_SECONDS
    assert resolve_admin_staff_user(page.wsgi_request) == qa_identities.admin


def test_shared_valkey_limiter_between_jwt_login_and_admin_login(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    qa_identities: QaIdentities,
    real_limiter: ValkeyRateLimiter,
) -> None:
    raw = _raw_valkey(settings)
    ip_one = _unique_ip()
    ip_two = _unique_ip()
    usernames = [qa_identities.admin.username]
    try:
        # First attempt on /auth/login/ consumes the shared pair/IP/username bucket.
        jwt_client = secure_client()
        token = fetch_csrf(jwt_client, "/auth/login/")
        first = jwt_client.post(
            "/auth/login/",
            {
                "username": qa_identities.admin.username,
                "password": "wrong-password-value",
                "csrfmiddlewaretoken": token,
            },
            secure=True,
            REMOTE_ADDR=ip_one,
        )
        assert first.status_code == 200
        assert ACCESS_COOKIE_NAME not in first.cookies
        assert RefreshSession.objects.count() == 0

        # /admin/login/ sees the same Valkey login bucket and returns 429 before auth.
        admin_client = secure_client()
        admin_token = fetch_csrf(admin_client, "/admin/login/")
        denied = admin_client.post(
            "/admin/login/",
            {
                "username": qa_identities.admin.username,
                "password": SYNTHETIC_PASSWORD,
                "csrfmiddlewaretoken": admin_token,
            },
            secure=True,
            REMOTE_ADDR=ip_one,
        )
        assert denied.status_code == 429
        assert denied["Retry-After"].isdigit()
        assert int(denied["Retry-After"]) >= 1
        assert ADMIN_SESSION_COOKIE_NAME not in denied.cookies
        assert admin_client.get("/admin/", secure=True).status_code == 302

        # Reverse direction: an admin attempt also consumes the shared bucket.
        other_client = secure_client()
        other_admin_token = fetch_csrf(other_client, "/admin/login/")
        first_admin = other_client.post(
            "/admin/login/",
            {
                "username": qa_identities.admin.username,
                "password": "wrong-password-value",
                "csrfmiddlewaretoken": other_admin_token,
            },
            secure=True,
            REMOTE_ADDR=ip_two,
        )
        assert first_admin.status_code == 200
        assert ADMIN_SESSION_COOKIE_NAME not in first_admin.cookies

        jwt_other = secure_client()
        jwt_other_token = fetch_csrf(jwt_other, "/auth/login/")
        denied_jwt = jwt_other.post(
            "/auth/login/",
            {
                "username": qa_identities.admin.username,
                "password": SYNTHETIC_PASSWORD,
                "csrfmiddlewaretoken": jwt_other_token,
            },
            secure=True,
            REMOTE_ADDR=ip_two,
        )
        assert denied_jwt.status_code == 429
        assert ACCESS_COOKIE_NAME not in denied_jwt.cookies
        assert RefreshSession.objects.count() == 0
    finally:
        # ip_two pair bucket also consumed; clean both unique IPs and username.
        _cleanup_login_keys(raw, ip=ip_one, usernames=usernames)
        _cleanup_login_keys(raw, ip=ip_two, usernames=usernames)
        raw.close()
        assert real_limiter is not None


def test_simultaneous_jwt_reader_and_admin_librarian_contours_and_independent_logout(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    qa_identities: QaIdentities,
) -> None:
    configure_http_auth(settings, monkeypatch)
    reader = qa_identities.r1
    librarian = qa_identities.librarian
    client = secure_client(enforce_csrf_checks=True)

    jwt_login = _jwt_login(client, reader.username)
    assert jwt_login.status_code == 302
    assert jwt_login["Location"] == "/account/"
    assert ACCESS_COOKIE_NAME in jwt_login.cookies
    assert REFRESH_COOKIE_NAME in jwt_login.cookies

    # Same browser client also logs into the separate Admin staff contour.
    admin_login = _admin_login(client, librarian.username)
    assert admin_login.status_code == 302
    assert admin_login["Location"] == "/admin/"
    assert ADMIN_SESSION_COOKIE_NAME in admin_login.cookies
    assert ACCESS_COOKIE_NAME in client.cookies
    assert REFRESH_COOKIE_NAME in client.cookies

    account = client.get("/account/", secure=True)
    assert account.status_code == 200
    account_html = account.content.decode()
    assert reader.username in account_html
    assert account.context is not None
    assert account.context["profile_user"].pk == reader.pk

    admin_index = client.get("/admin/", secure=True)
    assert admin_index.status_code == 200
    assert resolve_admin_staff_user(admin_index.wsgi_request) == librarian
    assert admin_index.wsgi_request.user.pk == librarian.pk
    assert role_for_user_id(int(librarian.pk)) == UserRole.Role.LIBRARIAN.value
    assert frozenset({"librarian", "admin"}) == ADMIN_STAFF_ROLES

    # Logout from Admin leaves the JWT refresh session and ordinary route intact.
    admin_token = _page_csrf(client, "/admin/")
    admin_logout = client.post(
        "/admin/logout/",
        {"csrfmiddlewaretoken": admin_token},
        secure=True,
    )
    assert admin_logout.status_code == 302
    assert admin_logout["Location"] == "/admin/login/"
    assert client.get("/admin/", secure=True).status_code == 302
    assert client.get("/account/", secure=True).status_code == 200
    session = RefreshSession.objects.get(user=reader)
    assert session.revoked_at is None

    # Logout from JWT leaves an independent Admin session intact.
    relogin = _admin_login(client, librarian.username)
    assert relogin.status_code == 302
    assert client.get("/admin/", secure=True).status_code == 200
    jwt_token = _page_csrf(client, "/account/")
    jwt_logout = client.post(
        "/auth/session/logout/",
        {"csrfmiddlewaretoken": jwt_token},
        secure=True,
    )
    assert jwt_logout.status_code == 302
    assert jwt_logout["Location"] == "/auth/login/"
    session.refresh_from_db()
    assert session.revoked_at is not None
    assert session.revoked_reason == RefreshSession.RevokedReason.LOGOUT
    assert client.get("/account/", secure=True).status_code == 302
    assert client.get("/admin/", secure=True).status_code == 200


def test_q3_admin_cannot_edit_flags_groups_or_permissions_directly_and_service_sync_audits(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    qa_identities: QaIdentities,
) -> None:
    configure_http_auth(settings, monkeypatch)
    admin_user = qa_identities.admin
    target = qa_identities.r1
    client = secure_client(enforce_csrf_checks=True)
    assert _admin_login(client, admin_user.username).status_code == 302

    manual_group = Group.objects.create(name="qa-manual-bypass-group")
    forbidden_perm = Permission.objects.get(
        content_type__app_label="audit",
        content_type__model="auditevent",
        codename="delete_auditevent",
    )
    change_url = f"/admin/accounts/user/{target.pk}/change/"
    form_page = client.get(change_url, secure=True)
    assert form_page.status_code == 200
    html = form_page.content.decode()
    for forbidden_input in (
        'name="is_staff"',
        'name="is_superuser"',
        'name="groups"',
        'name="user_permissions"',
        'name="password"',
    ):
        assert forbidden_input not in html
    assert 'name="role"' in html  # service-backed assign-role control only

    csrf = csrf_token_from_html(html)
    direct_change = client.post(
        change_url,
        {
            "username": target.username,
            "first_name": "Changed",
            "last_name": "Changed",
            "faculty": "Changed",
            "group": "Changed",
            "is_active": "on",
            "is_staff": "on",
            "is_superuser": "on",
            "groups": [str(manual_group.pk)],
            "user_permissions": [str(forbidden_perm.pk)],
            "password": "bypass-password-2026",
            "role": "admin",
            "csrfmiddlewaretoken": csrf,
        },
        secure=True,
    )
    assert direct_change.status_code == 403
    target.refresh_from_db()
    assert target.is_staff is False
    assert target.is_superuser is False
    assert target.groups.count() == 0
    assert target.user_permissions.count() == 0
    assert UserRole.objects.get(pk=target.pk).role == UserRole.Role.READER.value
    assert target.first_name == "QA"

    # Direct add / direct UserRole edit / direct Group edit are unavailable.
    users_before = User.objects.count()
    add_user = client.post(
        "/admin/accounts/user/add/",
        {
            "username": "qa_bypass_created",
            "first_name": "Bypass",
            "last_name": "User",
            "faculty": "QA",
            "group": "QA-1",
            "is_staff": "on",
            "is_superuser": "on",
            "role": "admin",
            "csrfmiddlewaretoken": csrf,
        },
        secure=True,
    )
    assert add_user.status_code == 403
    assert User.objects.count() == users_before
    assert not User.objects.filter(username="qa_bypass_created").exists()

    role_edit = client.post(
        f"/admin/accounts/userrole/{target.pk}/change/",
        {"user": str(target.pk), "role": "admin", "csrfmiddlewaretoken": csrf},
        secure=True,
    )
    assert role_edit.status_code == 403
    assert UserRole.objects.get(pk=target.pk).role == UserRole.Role.READER.value
    assert client.get("/admin/auth/group/", secure=True).status_code == 404
    assert (
        client.get(f"/admin/auth/group/{manual_group.pk}/change/", secure=True).status_code == 404
    )

    # Role change through the Admin service action synchronizes flags and audits.
    events_before = AuditEvent.objects.filter(action="user.roles_changed").count()
    assign = client.post(
        f"/admin/accounts/user/{target.pk}/assign-role/",
        {"role": UserRole.Role.LIBRARIAN.value, "csrfmiddlewaretoken": csrf},
        secure=True,
    )
    assert assign.status_code == 302
    assert assign["Location"] == change_url
    target.refresh_from_db()
    assert UserRole.objects.get(pk=target.pk).role == UserRole.Role.LIBRARIAN.value
    assert target.is_staff is True
    assert target.groups.count() == 0
    permission_pairs = {
        (str(app), str(codename))
        for app, codename in target.user_permissions.values_list(
            "content_type__app_label", "codename"
        )
    }
    assert ("catalog", "change_book") in permission_pairs
    assert ("circulation", "change_loan") in permission_pairs
    assert ("audit", "view_auditevent") in permission_pairs
    assert ("audit", "delete_auditevent") not in permission_pairs
    assert AuditEvent.objects.filter(action="user.roles_changed").count() == events_before + 1
    event = AuditEvent.objects.filter(action="user.roles_changed").order_by("-id").first()
    assert event is not None
    assert event.actor_id == admin_user.pk
    assert event.entity_id == target.pk
    assert event.payload == {
        "roles_before": ["reader"],
        "roles_after": ["librarian"],
    }


def test_q3_m1_m5_desynchronized_database_states_are_blocked_by_server(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    qa_identities: QaIdentities,
) -> None:
    configure_http_auth(settings, monkeypatch)
    cases = [
        ("M1", qa_identities.m1),
        ("M2", qa_identities.m2),
        ("M3", qa_identities.m3),
        ("M4", qa_identities.m4),
        ("M5", qa_identities.m5),
    ]
    assert {code for code, _ in cases} == {"M1", "M2", "M3", "M4", "M5"}
    for code, user in cases:
        # Even valid credentials do not establish an Admin session.
        login_client = secure_client(enforce_csrf_checks=True)
        token = fetch_csrf(login_client, "/admin/login/")
        login = login_client.post(
            "/admin/login/",
            {
                "username": user.username,
                "password": SYNTHETIC_PASSWORD,
                "csrfmiddlewaretoken": token,
            },
            secure=True,
        )
        assert login.status_code == 200, code
        assert "Не удалось войти" in login.content.decode(), code
        assert ADMIN_SESSION_COOKIE_NAME not in login.cookies, code
        assert ADMIN_SESSION_COOKIE_NAME not in login_client.cookies, code
        assert login_client.get("/admin/", secure=True).status_code == 302, code

        # Forced/flipped session state is also rejected on every protected read.
        forced = secure_client(enforce_csrf_checks=True)
        forced.force_login(user)
        session = forced.session
        session[ADMIN_AUTH_VERSION_SESSION_KEY] = user.auth_version
        session.save()
        for path in (
            "/admin/",
            "/admin/accounts/user/",
            "/admin/catalog/book/",
            "/admin/circulation/loan/",
            "/admin/audit/auditevent/",
            "/admin/accounts/user/recovery-code/",
        ):
            response = forced.get(path, secure=True)
            assert response.status_code == 302, (code, path, response.status_code)
            assert "/admin/login/" in response["Location"], (code, path)
            assert resolve_admin_staff_user(response.wsgi_request) is None, (code, path)

    # Defensive drift facts for the fixture states.
    assert UserRole.objects.get(pk=qa_identities.m1.pk).role == UserRole.Role.READER.value
    assert qa_identities.m1.is_staff is True
    assert (
        qa_identities.m1.user_permissions.filter(
            content_type__app_label="audit", codename="delete_auditevent"
        ).exists()
        is True
    )
    assert UserRole.objects.filter(pk=qa_identities.m2.pk).exists() is True
    assert qa_identities.m2.is_staff is False
    assert qa_identities.m3.is_staff is False
    assert not UserRole.objects.filter(pk=qa_identities.m4.pk).exists()
    assert qa_identities.m4.is_staff is True
    assert qa_identities.m5.is_superuser is True
    assert not UserRole.objects.filter(pk=qa_identities.m5.pk).exists()


def test_q5_direct_password_change_is_disabled_and_recovery_is_the_only_path(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    qa_identities: QaIdentities,
) -> None:
    configure_http_auth(settings, monkeypatch)
    admin_user = qa_identities.admin
    target = qa_identities.r2
    old_hash = target.password
    client = secure_client(enforce_csrf_checks=True)
    assert _admin_login(client, admin_user.username).status_code == 302
    index = client.get("/admin/", secure=True)
    assert index.status_code == 200
    assert "/admin/password_change/" not in index.content.decode()

    change_page = client.get(f"/admin/accounts/user/{target.pk}/change/", secure=True)
    assert change_page.status_code == 200
    change_html = change_page.content.decode()
    assert 'name="password"' not in change_html
    assert "/password/" not in change_html
    csrf = csrf_token_from_html(change_html)

    password_paths = (
        "/admin/password_change/",
        "/admin/password_change/done/",
        f"/admin/accounts/user/{target.pk}/password/",
    )
    for path in password_paths:
        assert client.get(path, secure=True).status_code == 403, path
        post_response = client.post(
            path,
            {
                "old_password": SYNTHETIC_PASSWORD,
                "new_password1": "direct-new-password-2026",
                "new_password2": "direct-new-password-2026",
                "password": "direct-new-password-2026",
                "csrfmiddlewaretoken": csrf,
            },
            secure=True,
        )
        assert post_response.status_code == 403, path

    direct_change = client.post(
        f"/admin/accounts/user/{target.pk}/change/",
        {
            "username": target.username,
            "first_name": target.first_name,
            "last_name": target.last_name,
            "faculty": target.faculty,
            "group": target.group,
            "password": "direct-new-password-2026",
            "csrfmiddlewaretoken": csrf,
        },
        secure=True,
    )
    assert direct_change.status_code == 403
    target.refresh_from_db()
    assert target.password == old_hash
    assert target.check_password(SYNTHETIC_PASSWORD)
    assert not target.check_password("direct-new-password-2026")

    # Recovery via Admin-issued one-time code is the supported reset path.
    recovery_page = client.get(
        f"/admin/accounts/user/recovery-code/?username={target.username}",
        secure=True,
    )
    assert recovery_page.status_code == 200
    recovery_csrf = csrf_token_from_html(recovery_page.content.decode())
    issued = client.post(
        "/admin/accounts/user/recovery-code/",
        {"username": target.username, "csrfmiddlewaretoken": recovery_csrf},
        secure=True,
    )
    assert issued.status_code == 200
    assert issued["Cache-Control"] == "no-store"
    match = CODE_RE.search(issued.content.decode())
    assert match is not None
    code = match.group(1)
    assert len(code) == 8 and code.isdigit()
    stored = RecoveryCode.objects.get(user=target, consumed_at__isnull=True)
    assert stored.code_hash != code
    assert code not in stored.code_hash

    new_password = "qa-recovered-by-admin-flow-2026"
    anonymous = secure_client(enforce_csrf_checks=True)
    recovery_token = fetch_csrf(anonymous, "/auth/recovery/")
    redeem = anonymous.post(
        "/auth/recovery/",
        {
            "code": code,
            "password": new_password,
            "confirm_password": new_password,
            "csrfmiddlewaretoken": recovery_token,
        },
        secure=True,
    )
    assert redeem.status_code == 302
    assert redeem["Location"] == "/auth/login/"
    target.refresh_from_db()
    assert target.check_password(new_password)
    assert not target.check_password(SYNTHETIC_PASSWORD)
    assert target.auth_version == 1
    actions = list(AuditEvent.objects.filter(entity_id=target.pk).values_list("action", flat=True))
    assert "user.recovery_code_issued" in actions
    assert "user.recovery_completed" in actions
    assert code not in str(
        list(AuditEvent.objects.filter(entity_id=target.pk).values_list("payload", flat=True))
    )


def test_admin_staff_operations_use_services_and_return_reversal_restores_copy_ok(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    qa_identities: QaIdentities,
) -> None:
    configure_http_auth(settings, monkeypatch)
    librarian = qa_identities.librarian
    reader = qa_identities.r1
    client = secure_client(enforce_csrf_checks=True)
    assert _admin_login(client, librarian.username).status_code == 302

    # Catalog create goes through LocalCatalogService and writes one audit event.
    add_author = client.get("/admin/catalog/author/add/", secure=True)
    assert add_author.status_code == 200
    author_csrf = csrf_token_from_html(add_author.content.decode())
    author_name = f"QA Admin Author {uuid4().hex[:8]}"
    created = client.post(
        "/admin/catalog/author/add/",
        {"name": author_name, "csrfmiddlewaretoken": author_csrf, "_save": "1"},
        secure=True,
    )
    assert created.status_code == 302
    author = Author.objects.get(name=author_name)
    assert (
        AuditEvent.objects.filter(
            action="author.created", entity_type="author", entity_id=author.pk
        ).count()
        == 1
    )

    category = Category.objects.create(name=f"QA Admin Category {uuid4().hex[:8]}")
    loan_book = Book.objects.create(
        title=f"QA Admin Loan Book {uuid4().hex[:8]}",
        category=category,
        isbn="",
    )
    copy = BookCopy.objects.create(
        book=loan_book,
        inventory_number=f"QA-ADMIN-COPY-{uuid4().hex[:8]}",
        status=BookCopy.Status.OK,
    )
    before_actions = set(
        AuditEvent.objects.filter(entity_type="loan").values_list("action", flat=True)
    )
    assert not before_actions

    issue_page = client.get("/admin/circulation/loan/issue/", secure=True)
    assert issue_page.status_code == 200
    issue_csrf = csrf_token_from_html(issue_page.content.decode())
    due_date = "2026-12-31"
    issued = client.post(
        "/admin/circulation/loan/issue/",
        {
            "reader_username": reader.username,
            "copy": str(copy.pk),
            "due_date": due_date,
            "csrfmiddlewaretoken": issue_csrf,
        },
        secure=True,
    )
    assert issued.status_code == 302
    loan = Loan.objects.get(copy=copy, reader=reader, status=Loan.Status.ACTIVE)
    assert loan.due_date.isoformat() == due_date
    issue_event = AuditEvent.objects.get(action="loan.issued", entity_id=loan.pk)
    assert issue_event.actor_id == librarian.pk

    return_page = client.get(f"/admin/circulation/loan/return/{loan.pk}/", secure=True)
    assert return_page.status_code == 200
    return_html = return_page.content.decode()
    match = re.search(r'name="idempotency_key" value="([^"]+)"', return_html)
    assert match is not None
    idempotency_key = match.group(1)
    return_csrf = csrf_token_from_html(return_html)
    returned = client.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {
            "copy_status": BookCopy.Status.DAMAGED.value,
            "idempotency_key": idempotency_key,
            "csrfmiddlewaretoken": return_csrf,
        },
        secure=True,
    )
    assert returned.status_code == 302
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert loan.closed_at is not None
    assert copy.status == BookCopy.Status.DAMAGED.value
    return_event = AuditEvent.objects.get(action="loan.returned", entity_id=loan.pk)

    # Admin return-reversal action calls the shared service: RETURNED -> ACTIVE,
    # copy always restored to OK (Q1), one compensating audit event.
    reverse_page = client.get(f"/admin/circulation/loan/reverse-return/{loan.pk}/", secure=True)
    assert reverse_page.status_code == 200
    reverse_csrf = csrf_token_from_html(reverse_page.content.decode())
    reversed_response = client.post(
        f"/admin/circulation/loan/reverse-return/{loan.pk}/",
        {"reason": "  QA mistaken return  ", "csrfmiddlewaretoken": reverse_csrf},
        secure=True,
    )
    assert reversed_response.status_code == 302
    loan.refresh_from_db()
    copy.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert loan.closed_at is None
    assert copy.status == BookCopy.Status.OK.value
    reversal = AuditEvent.objects.get(action="loan.return_reversal", entity_id=loan.pk)
    assert reversal.actor_id == librarian.pk
    assert reversal.payload["reason"] == "QA mistaken return"
    assert return_event.actor_id == librarian.pk
    assert AuditEvent.objects.filter(entity_type="loan", entity_id=loan.pk).count() == 3
    assert author.pk is not None


@pytest.mark.parametrize("as_superuser", [False, True])
def test_hard_delete_catalog_and_audit_mutations_forbidden_even_for_superuser(
    as_superuser: bool,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    qa_identities: QaIdentities,
) -> None:
    configure_http_auth(settings, monkeypatch)
    actor = qa_identities.superuser if as_superuser else qa_identities.admin
    client = secure_client(enforce_csrf_checks=True)
    assert _admin_login(client, actor.username).status_code == 302

    catalog_author = Author.objects.create(name=f"QA Delete Author {uuid4().hex[:8]}")
    category = Category.objects.create(name=f"QA Delete Category {uuid4().hex[:8]}")
    book = Book.objects.create(
        title=f"QA Delete Book {uuid4().hex[:8]}",
        category=category,
        isbn="",
    )
    copy = BookCopy.objects.create(
        book=book,
        inventory_number=f"QA-DELETE-COPY-{uuid4().hex[:8]}",
        status=BookCopy.Status.OK,
    )
    event = AuditEvent.objects.create(
        actor=actor,
        action="author.created",
        entity_type="author",
        entity_id=int(catalog_author.pk),
        correlation_id=uuid4(),
        payload={"changed_fields": ["name"]},
    )

    # No delete_selected action is exposed anywhere.
    assert "delete_selected" not in admin.site._actions
    assert "delete_selected" not in admin.site._global_actions
    for model in (Author, Category, Book, BookCopy):
        model_admin = admin.site._registry[model]
        request = client.get("/admin/", secure=True).wsgi_request
        assert model_admin.get_actions(request) == {}
        assert model_admin.has_delete_permission(request) is False

    csrf = _page_csrf(client, "/admin/catalog/author/")
    delete_targets = [
        ("author", catalog_author, f"/admin/catalog/author/{catalog_author.pk}/delete/"),
        ("category", category, f"/admin/catalog/category/{category.pk}/delete/"),
        ("book", book, f"/admin/catalog/book/{book.pk}/delete/"),
        ("copy", copy, f"/admin/catalog/bookcopy/{copy.pk}/delete/"),
    ]
    for label, obj, delete_url in delete_targets:
        get_response = client.get(delete_url, secure=True)
        assert get_response.status_code == 403, (label, get_response.status_code)
        post_response = client.post(
            delete_url,
            {"post": "yes", "csrfmiddlewaretoken": csrf},
            secure=True,
        )
        assert post_response.status_code == 403, (label, post_response.status_code)
        assert type(obj).objects.filter(pk=obj.pk).exists(), label

    # Bulk delete_selected POST against changelists is refused.
    for model_label, selected_id in (
        ("author", catalog_author.pk),
        ("category", category.pk),
        ("book", book.pk),
        ("bookcopy", copy.pk),
    ):
        changelist = f"/admin/catalog/{model_label}/"
        page = client.get(changelist, secure=True)
        assert page.status_code == 200
        token = csrf_token_from_html(page.content.decode())
        bulk = client.post(
            changelist,
            {
                "action": "delete_selected",
                "_selected_action": [str(selected_id)],
                "post": "yes",
                "csrfmiddlewaretoken": token,
            },
            secure=True,
        )
        assert bulk.status_code in (400, 403), (model_label, bulk.status_code)

    assert Author.objects.filter(pk=catalog_author.pk).exists()
    assert Category.objects.filter(pk=category.pk).exists()
    assert Book.objects.filter(pk=book.pk).exists()
    assert BookCopy.objects.filter(pk=copy.pk).exists()

    # AuditEvent is strictly read-only for every role including superuser.
    audit_admin = admin.site._registry[AuditEvent]
    request = client.get("/admin/", secure=True).wsgi_request
    assert audit_admin.has_view_permission(request) is True
    assert audit_admin.has_add_permission(request) is False
    assert audit_admin.has_change_permission(request) is False
    assert audit_admin.has_delete_permission(request) is False
    assert audit_admin.get_actions(request) == {}

    audit_list = client.get("/admin/audit/auditevent/", secure=True)
    assert audit_list.status_code == 200
    audit_html = audit_list.content.decode()
    assert "delete_selected" not in audit_html
    audit_csrf = csrf_token_from_html(audit_html)
    bulk_audit = client.post(
        "/admin/audit/auditevent/",
        {
            "action": "delete_selected",
            "_selected_action": [str(event.pk)],
            "post": "yes",
            "csrfmiddlewaretoken": audit_csrf,
        },
        secure=True,
    )
    assert bulk_audit.status_code in (400, 403)
    assert AuditEvent.objects.filter(pk=event.pk).exists()

    change_url = f"/admin/audit/auditevent/{event.pk}/change/"
    change_get = client.get(change_url, secure=True)
    assert change_get.status_code == 200
    change_html = change_get.content.decode()
    assert 'name="action"' not in change_html or "readonly" in change_html.lower()
    change_post = client.post(
        change_url,
        {
            "action": "user.deactivated",
            "entity_type": "user",
            "entity_id": str(event.entity_id),
            "correlation_id": str(event.correlation_id),
            "payload": "{}",
            "csrfmiddlewaretoken": csrf_token_from_html(change_html),
        },
        secure=True,
    )
    assert change_post.status_code == 403
    event.refresh_from_db()
    assert event.action == "author.created"
    assert event.payload == {"changed_fields": ["name"]}

    delete_audit_url = f"/admin/audit/auditevent/{event.pk}/delete/"
    assert client.get(delete_audit_url, secure=True).status_code == 403
    assert (
        client.post(
            delete_audit_url,
            {"post": "yes", "csrfmiddlewaretoken": audit_csrf},
            secure=True,
        ).status_code
        == 403
    )
    assert client.get("/admin/audit/auditevent/add/", secure=True).status_code == 403
    assert AuditEvent.objects.filter(pk=event.pk).exists()
    assert event.action == "author.created"
