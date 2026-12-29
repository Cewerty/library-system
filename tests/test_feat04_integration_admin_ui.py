from __future__ import annotations

import re
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from django.conf import settings as django_settings
from django.contrib import admin
from django.contrib.auth.models import Group
from django.test import Client
from django.utils import timezone

from accounts.admin_site import (
    ADMIN_AUTH_VERSION_SESSION_KEY,
    ADMIN_SESSION_AGE_SECONDS,
    ADMIN_SESSION_COOKIE_NAME,
    ProtectedAdminSite,
    resolve_admin_staff_user,
)
from accounts.models import RecoveryCode, RefreshSession, User, UserRole
from accounts.services import DjangoUserAccessService
from audit.models import AuditEvent
from catalog.models import Author, Book, BookCopy, Category
from circulation.constants import CLUB_TZ
from circulation.models import Loan
from circulation.queries import available_count
from tests.factories import make_user
from tests.feat01.helpers import (
    VALID_PASSWORD,
    VALID_REGISTRATION,
    configure_auth_settings,
    extract_csrf,
    secure_client,
)

pytestmark = [pytest.mark.integration]


def _role(actor: User, target: User, role: str) -> User:
    DjangoUserAccessService().assign_role(
        actor,
        int(target.pk),
        role,
        correlation_id=uuid4(),
    )
    target.refresh_from_db()
    return target


def _bootstrap_admin(username: str = "feat04_bootstrap_admin") -> User:
    actor = make_user(
        username=username,
        password=VALID_PASSWORD,
        role="admin",
        is_staff=True,
    )
    return _role(actor, actor, "admin")


def _admin_login(client: Client, username: str, password: str = VALID_PASSWORD) -> None:
    page = client.get("/admin/login/", secure=True)
    assert page.status_code == 200
    token = extract_csrf(page.content.decode())
    response = client.post(
        "/admin/login/",
        {"username": username, "password": password, "csrfmiddlewaretoken": token},
        secure=True,
    )
    assert response.status_code == 302, response.content[:500]
    assert response["Location"] == "/admin/"


def _post_with_csrf(client: Client, path: str, data: dict[str, Any]) -> Any:
    page = client.get(path, secure=True)
    assert page.status_code == 200, (path, page.status_code)
    token = extract_csrf(page.content.decode())
    payload: dict[str, Any] = {"csrfmiddlewaretoken": token, **data}
    return client.post(path, payload, secure=True)


def _post_action_with_csrf(
    client: Client,
    *,
    page_path: str,
    action_path: str,
    data: dict[str, Any] | None = None,
) -> Any:
    page = client.get(page_path, secure=True)
    assert page.status_code == 200, (page_path, page.status_code)
    token = extract_csrf(page.content.decode())
    payload: dict[str, Any] = {"csrfmiddlewaretoken": token, **(data or {})}
    return client.post(action_path, payload, secure=True)


def _extract_hidden(html: str, name: str) -> str:
    match = re.search(rf'name="{re.escape(name)}" value="([^"]+)"', html)
    assert match is not None, f"hidden input {name} missing"
    return match.group(1)


def test_protected_admin_site_settings_and_registrations() -> None:
    assert isinstance(admin.site, ProtectedAdminSite)
    assert django_settings.SESSION_ENGINE == "django.contrib.sessions.backends.db"
    assert (
        django_settings.SESSION_COOKIE_NAME
        == ADMIN_SESSION_COOKIE_NAME
        == ("__Secure-library_admin_session")
    )
    assert django_settings.SESSION_COOKIE_PATH == "/admin/"
    assert django_settings.SESSION_COOKIE_SECURE is True
    assert django_settings.SESSION_COOKIE_HTTPONLY is True
    assert django_settings.SESSION_COOKIE_SAMESITE == "Lax"
    assert django_settings.SESSION_COOKIE_AGE == ADMIN_SESSION_AGE_SECONDS == 8 * 3600
    assert django_settings.SESSION_SAVE_EVERY_REQUEST is True
    assert django_settings.SESSION_COOKIE_DOMAIN is None
    for model in (
        Author,
        Category,
        Book,
        BookCopy,
        AuditEvent,
        Loan,
        User,
        UserRole,
        RefreshSession,
        RecoveryCode,
    ):
        assert admin.site.is_registered(model), model
    assert not admin.site.is_registered(Group)
    assert "delete_selected" not in admin.site._actions


@pytest.mark.django_db
def test_admin_login_cookie_contract_and_contour_isolation(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path, root_urlconf="config.urls")
    bootstrap = _bootstrap_admin("feat04_cookie_admin")
    librarian = make_user(username="feat04_cookie_lib", password=VALID_PASSWORD, role="reader")
    _role(bootstrap, librarian, "librarian")
    reader = make_user(username="feat04_cookie_reader", password=VALID_PASSWORD, role="reader")

    client = secure_client(enforce_csrf_checks=True)
    _admin_login(client, librarian.username)
    assert resolve_admin_staff_user(client.get("/admin/", secure=True).wsgi_request) is not None
    assert client.session[ADMIN_AUTH_VERSION_SESSION_KEY] == librarian.auth_version

    cookies = client.cookies
    admin_cookie = cookies[ADMIN_SESSION_COOKIE_NAME]
    assert admin_cookie["path"] == "/admin/"
    assert admin_cookie["secure"] is True
    assert admin_cookie["httponly"] is True
    assert admin_cookie["samesite"] == "Lax"
    assert not admin_cookie["domain"]
    assert "__Host-library_access" not in client.cookies
    assert "__Secure-library_refresh" not in client.cookies

    index = client.get("/admin/", secure=True)
    assert index.status_code == 200
    index_html = index.content.decode()
    assert "__Secure-library_admin_session" not in index_html
    assert 'href="/admin/password_change/"' not in index_html
    assert 'href="/catalog/"' in index_html
    assert RefreshSession.objects.count() == 0

    # Staff session does not authenticate ordinary JWT routes.
    account = client.get("/account/", secure=True)
    assert account.status_code == 302
    assert account["Location"] == "/auth/login/"

    # JWT access does not open Admin without a staff session.
    reader_client = secure_client(enforce_csrf_checks=True)
    login_page = reader_client.get("/auth/login/", secure=True)
    login_token = extract_csrf(login_page.content.decode())
    login = reader_client.post(
        "/auth/login/",
        {
            "username": reader.username,
            "password": VALID_PASSWORD,
            "csrfmiddlewaretoken": login_token,
        },
        secure=True,
    )
    assert login.status_code == 302
    assert reader_client.get("/account/", secure=True).status_code == 200
    denied_admin = reader_client.get("/admin/", secure=True)
    assert denied_admin.status_code == 302
    assert "/admin/login/" in denied_admin["Location"]

    # Admin logout is POST+CSRF, clears only the staff session and is independent.
    logout_without_csrf = client.post("/admin/logout/", secure=True)
    assert logout_without_csrf.status_code == 403
    admin_page = client.get("/admin/", secure=True)
    logout_token = extract_csrf(admin_page.content.decode())
    logout = client.post(
        "/admin/logout/",
        {"csrfmiddlewaretoken": logout_token},
        secure=True,
    )
    assert logout.status_code == 302
    assert logout["Location"] == "/admin/login/"
    assert client.get("/admin/", secure=True).status_code == 302
    # JWT contour of the reader remains valid after the admin logout.
    assert reader_client.get("/account/", secure=True).status_code == 200


@pytest.mark.django_db
def test_spec_end_to_end_admin_catalog_circulation_audit(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path, root_urlconf="config.urls")
    bootstrap = _bootstrap_admin("feat04_flow_bootstrap")
    librarian = make_user(username="feat04_flow_lib", password=VALID_PASSWORD, role="reader")
    _role(bootstrap, librarian, "librarian")
    other_reader = make_user(username="feat04_other_reader", password=VALID_PASSWORD, role="reader")
    admin_user = make_user(username="feat04_full_admin", password=VALID_PASSWORD, role="reader")
    _role(bootstrap, admin_user, "admin")

    # 1. Reader self-registration and JWT login.
    public = secure_client(enforce_csrf_checks=True)
    register_page = public.get("/auth/register/", secure=True)
    register_token = extract_csrf(register_page.content.decode())
    registration = public.post(
        "/auth/register/",
        {
            **VALID_REGISTRATION,
            "username": "feat04_self_reader",
            "csrfmiddlewaretoken": register_token,
        },
        secure=True,
    )
    assert registration.status_code == 302
    assert registration["Location"] == "/auth/login/"
    reader = User.objects.get(username="feat04_self_reader")
    assert reader.is_staff is False
    assert UserRole.objects.get(pk=reader.pk).role == "reader"

    reader_client = secure_client(enforce_csrf_checks=True)
    login_page = reader_client.get("/auth/login/", secure=True)
    login_token = extract_csrf(login_page.content.decode())
    reader_login = reader_client.post(
        "/auth/login/",
        {
            "username": "feat04_self_reader",
            "password": VALID_PASSWORD,
            "csrfmiddlewaretoken": login_token,
        },
        secure=True,
    )
    assert reader_login.status_code == 302
    assert reader_login["Location"] == "/account/"

    # 2. Librarian adds Author, Category, Book with author and two copies via Admin.
    librarian_admin = secure_client(enforce_csrf_checks=True)
    _admin_login(librarian_admin, librarian.username)
    author_response = _post_with_csrf(
        librarian_admin,
        "/admin/catalog/author/add/",
        {"name": "Feat04 Integration Author", "_save": "1"},
    )
    assert author_response.status_code == 302
    category_response = _post_with_csrf(
        librarian_admin,
        "/admin/catalog/category/add/",
        {"name": "Feat04 Integration Category", "_save": "1"},
    )
    assert category_response.status_code == 302
    author = Author.objects.get(name="Feat04 Integration Author")
    category = Category.objects.get(name="Feat04 Integration Category")

    book_response = _post_with_csrf(
        librarian_admin,
        "/admin/catalog/book/add/",
        {
            "title": "Feat04 Integration Book",
            "category": str(category.pk),
            "isbn": "978-FEAT04-INT",
            "authors": [str(author.pk)],
            "_save": "1",
        },
    )
    assert book_response.status_code == 302
    book = Book.objects.get(title="Feat04 Integration Book")
    assert list(book.authors.values_list("pk", flat=True)) == [author.pk]

    copy_numbers = ("FEAT04-INT-001", "FEAT04-INT-002")
    for inventory_number in copy_numbers:
        copy_response = _post_with_csrf(
            librarian_admin,
            "/admin/catalog/bookcopy/add/",
            {
                "book": str(book.pk),
                "inventory_number": inventory_number,
                "_save": "1",
            },
        )
        assert copy_response.status_code == 302
    copy1, copy2 = list(BookCopy.objects.filter(book=book).order_by("inventory_number"))
    assert copy1.status == BookCopy.Status.OK
    assert copy2.status == BookCopy.Status.OK
    assert AuditEvent.objects.filter(action="book.created", entity_id=book.pk).count() == 1

    # 3. Reader finds the book and sees availability 2.
    catalog = reader_client.get(f"/catalog/{book.pk}/", secure=True)
    assert catalog.status_code == 200
    catalog_html = catalog.content.decode()
    assert "Feat04 Integration Book" in catalog_html
    assert "Feat04 Integration Author" in catalog_html
    assert available_count(book.pk) == 2
    assert re.search(r"Доступно:\s*2", catalog_html)

    # 4. Librarian issues one copy with default due date +14 club days.
    issue_page = librarian_admin.get("/admin/circulation/loan/issue/", secure=True)
    assert issue_page.status_code == 200
    issue_html = issue_page.content.decode()
    issue_token = extract_csrf(issue_html)
    due_date = timezone.now().astimezone(CLUB_TZ).date() + timedelta(days=14)
    assert f'value="{due_date.isoformat()}"' in issue_html
    issue = librarian_admin.post(
        "/admin/circulation/loan/issue/",
        {
            "csrfmiddlewaretoken": issue_token,
            "reader_username": reader.username,
            "copy": str(copy1.pk),
            "due_date": due_date.isoformat(),
        },
        secure=True,
    )
    assert issue.status_code == 302
    loan = Loan.objects.get(copy=copy1, reader=reader, status=Loan.Status.ACTIVE)
    assert loan.due_date == due_date
    assert available_count(book.pk) == 1
    assert re.search(
        r"Доступно:\s*1",
        reader_client.get(f"/catalog/{book.pk}/", secure=True).content.decode(),
    )

    # 5. Reader sees the loan; another reader does not.
    account = reader_client.get("/account/", secure=True)
    assert account.status_code == 200
    assert "Feat04 Integration Book" in account.content.decode()

    other_client = secure_client(enforce_csrf_checks=True)
    other_login_page = other_client.get("/auth/login/", secure=True)
    other_token = extract_csrf(other_login_page.content.decode())
    other_login = other_client.post(
        "/auth/login/",
        {
            "username": other_reader.username,
            "password": VALID_PASSWORD,
            "csrfmiddlewaretoken": other_token,
        },
        secure=True,
    )
    assert other_login.status_code == 302
    other_account = other_client.get("/account/", secure=True)
    assert other_account.status_code == 200
    assert "Feat04 Integration Book" not in other_account.content.decode()

    # 6. Guarded archive of a copy with an ACTIVE loan is rejected; repeated
    # restore of an already non-archived copy is an idempotent no-op even with
    # an ACTIVE loan (AC-CAT-08) and creates no audit event.
    archive_before = AuditEvent.objects.filter(
        action__startswith="book_copy.", entity_id=copy1.pk
    ).count()
    copy_change_path = f"/admin/catalog/bookcopy/{copy1.pk}/change/"
    blocked_archive = _post_action_with_csrf(
        librarian_admin,
        page_path=copy_change_path,
        action_path=f"/admin/catalog/bookcopy/{copy1.pk}/archive/",
    )
    assert blocked_archive.status_code == 302
    copy1.refresh_from_db()
    assert copy1.archived_at is None
    assert (
        AuditEvent.objects.filter(action__startswith="book_copy.", entity_id=copy1.pk).count()
        == archive_before
    )

    noop_restore = _post_action_with_csrf(
        librarian_admin,
        page_path=copy_change_path,
        action_path=f"/admin/catalog/bookcopy/{copy1.pk}/restore/",
    )
    assert noop_restore.status_code == 302
    copy1.refresh_from_db()
    assert copy1.archived_at is None
    assert (
        AuditEvent.objects.filter(action__startswith="book_copy.", entity_id=copy1.pk).count()
        == archive_before
    )

    # 7. Librarian returns with OK: availability 2, history and audit preserved.
    return_page = librarian_admin.get(f"/admin/circulation/loan/return/{loan.pk}/", secure=True)
    assert return_page.status_code == 200
    return_html = return_page.content.decode()
    return_token = extract_csrf(return_html)
    idempotency_key = _extract_hidden(return_html, "idempotency_key")
    returned = librarian_admin.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {
            "csrfmiddlewaretoken": return_token,
            "copy_status": "OK",
            "idempotency_key": idempotency_key,
        },
        secure=True,
    )
    assert returned.status_code == 302
    loan.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert loan.closed_at is not None
    assert available_count(book.pk) == 2
    assert re.search(
        r"Доступно:\s*2",
        reader_client.get(f"/catalog/{book.pk}/", secure=True).content.decode(),
    )
    assert AuditEvent.objects.filter(action="loan.issued", entity_id=loan.pk).count() == 1
    assert AuditEvent.objects.filter(action="loan.returned", entity_id=loan.pk).count() == 1

    # Replay of the same return key returns the saved result without new audit.
    replay = librarian_admin.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {
            "csrfmiddlewaretoken": return_token,
            "copy_status": "OK",
            "idempotency_key": idempotency_key,
        },
        secure=True,
    )
    assert replay.status_code == 302
    assert AuditEvent.objects.filter(action="loan.returned", entity_id=loan.pk).count() == 1

    # 8. Audit scope: librarian sees catalog/loan events only; admin sees full.
    lib_audit = librarian_admin.get("/admin/audit/auditevent/", secure=True)
    assert lib_audit.status_code == 200
    lib_audit_html = lib_audit.content.decode()
    assert "loan.issued" in lib_audit_html
    assert "user.roles_changed" not in lib_audit_html
    admin_client = secure_client(enforce_csrf_checks=True)
    _admin_login(admin_client, admin_user.username)
    admin_audit = admin_client.get("/admin/audit/auditevent/", secure=True)
    assert admin_audit.status_code == 200
    assert "user.roles_changed" in admin_audit.content.decode()
    # Direct ID of an accounts event is not readable by a librarian.
    roles_event = AuditEvent.objects.filter(action="user.roles_changed").first()
    assert roles_event is not None
    denied_event = librarian_admin.get(
        f"/admin/audit/auditevent/{roles_event.pk}/change/", secure=True
    )
    assert denied_event.status_code in (302, 403, 404)

    # 9. Hard delete and AuditEvent mutations are blocked even for superuser,
    # with a valid CSRF token so the refusal comes from the permission block.
    bootstrap.is_superuser = True
    bootstrap.save(update_fields=["is_superuser"])
    super_client = secure_client(enforce_csrf_checks=True)
    _admin_login(super_client, bootstrap.username)
    for page_path, delete_path in (
        (
            f"/admin/catalog/book/{book.pk}/change/",
            f"/admin/catalog/book/{book.pk}/delete/",
        ),
        (
            f"/admin/audit/auditevent/{roles_event.pk}/change/",
            f"/admin/audit/auditevent/{roles_event.pk}/delete/",
        ),
        (
            f"/admin/catalog/bookcopy/{copy1.pk}/change/",
            f"/admin/catalog/bookcopy/{copy1.pk}/delete/",
        ),
    ):
        response = _post_action_with_csrf(
            super_client,
            page_path=page_path,
            action_path=delete_path,
            data={"post": "yes"},
        )
        assert response.status_code in (403, 404), delete_path
    assert Book.objects.filter(pk=book.pk).exists()
    assert AuditEvent.objects.filter(pk=roles_event.pk).exists()
    assert BookCopy.objects.filter(pk=copy1.pk).exists()


@pytest.mark.django_db
def test_catalog_archived_visibility_uses_jwt_and_not_staff_session(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    configure_auth_settings(settings, monkeypatch, tmp_path, root_urlconf="config.urls")
    bootstrap = _bootstrap_admin("feat04_catalog_scope_admin")
    librarian = make_user(
        username="feat04_catalog_scope_lib", password=VALID_PASSWORD, role="reader"
    )
    _role(bootstrap, librarian, "librarian")
    archived = Book.objects.create(
        title="Feat04 Archived Scope Book",
        category=Category.objects.create(name="Feat04 Scope Category"),
        archived_at=timezone.now(),
    )

    # Librarian with JWT can explicitly include archived catalog entries.
    librarian_client = secure_client(enforce_csrf_checks=True)
    login_page = librarian_client.get("/auth/login/", secure=True)
    login_token = extract_csrf(login_page.content.decode())
    logged_in = librarian_client.post(
        "/auth/login/",
        {
            "username": librarian.username,
            "password": VALID_PASSWORD,
            "csrfmiddlewaretoken": login_token,
        },
        secure=True,
    )
    assert logged_in.status_code == 302
    jwt_response = librarian_client.get("/catalog/", {"archived": "1"}, secure=True)
    assert jwt_response.status_code == 200
    assert archived.title in jwt_response.content.decode()
    assert librarian_client.get(f"/catalog/{archived.pk}/", secure=True).status_code == 200

    # A valid Admin staff session alone must not authenticate the catalog route.
    staff_only = secure_client(enforce_csrf_checks=True)
    _admin_login(staff_only, bootstrap.username)
    staff_catalog = staff_only.get("/catalog/", {"archived": "1"}, secure=True)
    assert staff_catalog.status_code == 200
    assert archived.title not in staff_catalog.content.decode()
    assert staff_only.get(f"/catalog/{archived.pk}/", secure=True).status_code == 404
