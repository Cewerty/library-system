from __future__ import annotations

from uuid import uuid4

import pytest
from django.contrib import admin
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from django.test import Client, RequestFactory

from accounts.models import UserRole
from accounts.services import DjangoUserAccessService
from audit.models import AuditEvent
from catalog.models import BookCopy
from circulation.models import Loan
from circulation.permissions import require_operator
from tests.factories import make_book_copy, make_loan, make_user
from tests.feat04.loans_helpers import (
    extract_csrf,
    extract_idempotency_key,
    issue_loan,
    login_client,
    make_admin_actor,
    make_librarian,
    make_staff_reader_with_loan_permissions,
)

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def _staff_paths(loan_id: int) -> list[str]:
    return [
        "/admin/circulation/loan/issue/",
        "/admin/circulation/loan/reader-lookup/",
        "/admin/circulation/loan/active/",
        "/admin/circulation/loan/overdue/",
        f"/admin/circulation/loan/return/{loan_id}/",
        f"/admin/circulation/loan/lost/{loan_id}/",
        f"/admin/circulation/loan/cancel/{loan_id}/",
        f"/admin/circulation/loan/reverse-return/{loan_id}/",
    ]


def _admin_paths(loan_id: int) -> list[str]:
    return [
        "/admin/circulation/loan/",
        f"/admin/circulation/loan/{loan_id}/change/",
        "/admin/circulation/loan/add/",
        f"/admin/circulation/loan/{loan_id}/delete/",
    ]


def test_anonymous_and_reader_denied_all_staff_endpoints_and_direct_urls() -> None:
    admin_actor = make_admin_actor()
    librarian = make_librarian(admin_actor)
    reader = make_user(username="loans_plain_reader")
    staff_reader = make_staff_reader_with_loan_permissions()
    loan = issue_loan(librarian, copy=make_book_copy(), reader=reader)
    copy_for_post = make_book_copy()
    audit_count = AuditEvent.objects.count()

    anon = Client()
    reader_client = login_client(reader)
    staff_reader_client = login_client(staff_reader)

    for client in (anon, reader_client):
        for path in [*_staff_paths(int(loan.pk)), *_admin_paths(int(loan.pk))]:
            response = client.get(path, secure=True)
            assert response.status_code in (302, 403), (path, response.status_code)
        for path in (
            "/admin/circulation/loan/issue/",
            "/admin/circulation/loan/return/" + str(loan.pk) + "/",
            "/admin/circulation/loan/lost/" + str(loan.pk) + "/",
            "/admin/circulation/loan/cancel/" + str(loan.pk) + "/",
            "/admin/circulation/loan/reverse-return/" + str(loan.pk) + "/",
            "/admin/circulation/loan/" + str(loan.pk) + "/change/",
            "/admin/circulation/loan/" + str(loan.pk) + "/delete/",
            "/admin/circulation/loan/add/",
        ):
            response = client.post(path, {"reason": "x"}, secure=True)
            assert response.status_code in (302, 403), (path, response.status_code)

    # A staff user whose current UserRole is reader is denied even if stale
    # Django permissions were manually attached (defense-in-depth). The
    # protected AdminSite rejects the inconsistent role before any view runs
    # and redirects to the Admin login contour.
    for path in _staff_paths(int(loan.pk)):
        response = staff_reader_client.get(path, secure=True)
        assert response.status_code == 302, path
        assert "/admin/login/" in response["Location"], path
    for path in _admin_paths(int(loan.pk)):
        response = staff_reader_client.get(path, secure=True)
        assert response.status_code == 302, path
        assert "/admin/login/" in response["Location"], path
    for path in (
        "/admin/circulation/loan/issue/",
        "/admin/circulation/loan/return/" + str(loan.pk) + "/",
        "/admin/circulation/loan/lost/" + str(loan.pk) + "/",
        "/admin/circulation/loan/cancel/" + str(loan.pk) + "/",
        "/admin/circulation/loan/reverse-return/" + str(loan.pk) + "/",
        "/admin/circulation/loan/" + str(loan.pk) + "/change/",
        "/admin/circulation/loan/" + str(loan.pk) + "/delete/",
        "/admin/circulation/loan/add/",
    ):
        response = staff_reader_client.post(path, {"reason": "x"}, secure=True)
        assert response.status_code == 302, path
        assert "/admin/login/" in response["Location"], path

    # No denied request mutated subject state or created audit events.
    loan.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert Loan.objects.count() == 1
    assert BookCopy.objects.filter(pk=copy_for_post.pk).exists()
    assert AuditEvent.objects.count() == audit_count


def test_permissions_and_current_role_rechecked_on_each_request() -> None:
    admin_actor = make_admin_actor()
    librarian = make_librarian(admin_actor)
    reader = make_user(username="loans_role_reader")
    copy = make_book_copy()
    client = login_client(librarian)

    response = client.get("/admin/circulation/loan/issue/", secure=True)
    assert response.status_code == 200

    # Removing the Django permission denies access even with librarian role.
    view_perm = Permission.objects.get(content_type__app_label="circulation", codename="view_loan")
    librarian.user_permissions.remove(view_perm)
    assert client.get("/admin/circulation/loan/active/", secure=True).status_code == 403
    librarian.user_permissions.add(view_perm)
    assert client.get("/admin/circulation/loan/active/", secure=True).status_code == 200

    # Downgrading UserRole denies access on the next request even if stale
    # permissions remain in memory/DB; the protected site invalidates the
    # admin session and redirects to the Admin login contour.
    UserRole.objects.filter(user=librarian).update(role=UserRole.Role.READER)
    active_response = client.get("/admin/circulation/loan/active/", secure=True)
    assert active_response.status_code == 302
    assert "/admin/login/" in active_response["Location"]
    issue_response = client.get("/admin/circulation/loan/issue/", secure=True)
    assert issue_response.status_code == 302
    assert "/admin/login/" in issue_response["Location"]
    response = client.post(
        "/admin/circulation/loan/issue/",
        {
            "reader_username": reader.username,
            "copy": copy.pk,
            "due_date": "2099-01-01",
        },
        secure=True,
    )
    assert response.status_code == 302
    assert "/admin/login/" in response["Location"]
    assert Loan.objects.count() == 0


def test_csrf_enforced_and_get_does_not_mutate() -> None:
    admin_actor = make_admin_actor()
    librarian = make_librarian(admin_actor)
    reader = make_user(username="loans_csrf_reader")
    client = login_client(librarian, enforce_csrf=True)
    audit_before = AuditEvent.objects.count()

    # GET screens never mutate.
    issue_get = client.get("/admin/circulation/loan/issue/", secure=True)
    assert issue_get.status_code == 200
    assert Loan.objects.count() == 0
    assert AuditEvent.objects.count() == audit_before
    issue_csrf = extract_csrf(issue_get.content.decode())

    # Issue without CSRF is rejected before the view/service.
    no_csrf = client.post(
        "/admin/circulation/loan/issue/",
        {
            "reader_username": reader.username,
            "copy": make_book_copy().pk,
            "due_date": "2099-01-01",
        },
        secure=True,
    )
    assert no_csrf.status_code == 403
    assert Loan.objects.count() == 0
    assert AuditEvent.objects.count() == audit_before

    copy = make_book_copy()
    issued = client.post(
        "/admin/circulation/loan/issue/",
        {
            "csrfmiddlewaretoken": issue_csrf,
            "reader_username": reader.username,
            "copy": copy.pk,
            "due_date": "2099-01-01",
        },
        secure=True,
    )
    assert issued.status_code == 302
    loan = Loan.objects.get()
    assert loan.status == Loan.Status.ACTIVE

    # Return: missing CSRF does nothing; valid CSRF succeeds.
    return_get = client.get(f"/admin/circulation/loan/return/{loan.pk}/", secure=True)
    assert return_get.status_code == 200
    return_html = return_get.content.decode()
    return_csrf = extract_csrf(return_html)
    return_key = extract_idempotency_key(return_html)
    assert Loan.objects.get(pk=loan.pk).status == Loan.Status.ACTIVE
    return_no_csrf = client.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {"copy_status": "OK", "idempotency_key": return_key},
        secure=True,
    )
    assert return_no_csrf.status_code == 403
    loan.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert AuditEvent.objects.filter(action="loan.returned").count() == 0
    return_ok = client.post(
        f"/admin/circulation/loan/return/{loan.pk}/",
        {
            "csrfmiddlewaretoken": return_csrf,
            "copy_status": "OK",
            "idempotency_key": return_key,
        },
        secure=True,
    )
    assert return_ok.status_code == 302
    loan.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED

    # Mark lost: missing CSRF does nothing; valid CSRF succeeds.
    loan_lost = issue_loan(librarian, copy=make_book_copy(), reader=reader)
    lost_get = client.get(f"/admin/circulation/loan/lost/{loan_lost.pk}/", secure=True)
    assert lost_get.status_code == 200
    lost_csrf = extract_csrf(lost_get.content.decode())
    assert (
        client.post(
            f"/admin/circulation/loan/lost/{loan_lost.pk}/",
            {"csrfmiddlewaretoken": ""},
            secure=True,
        ).status_code
        == 403
    )
    loan_lost.refresh_from_db()
    assert loan_lost.status == Loan.Status.ACTIVE
    assert AuditEvent.objects.filter(action="loan.lost").count() == 0
    lost_ok = client.post(
        f"/admin/circulation/loan/lost/{loan_lost.pk}/",
        {"csrfmiddlewaretoken": lost_csrf},
        secure=True,
    )
    assert lost_ok.status_code == 302
    loan_lost.refresh_from_db()
    assert loan_lost.status == Loan.Status.LOST

    # Cancel: missing CSRF does nothing; valid CSRF succeeds.
    loan_cancel = issue_loan(librarian, copy=make_book_copy(), reader=reader)
    cancel_get = client.get(f"/admin/circulation/loan/cancel/{loan_cancel.pk}/", secure=True)
    assert cancel_get.status_code == 200
    cancel_csrf = extract_csrf(cancel_get.content.decode())
    assert (
        client.post(
            f"/admin/circulation/loan/cancel/{loan_cancel.pk}/",
            {"reason": "ошибка"},
            secure=True,
        ).status_code
        == 403
    )
    loan_cancel.refresh_from_db()
    assert loan_cancel.status == Loan.Status.ACTIVE
    assert AuditEvent.objects.filter(action="loan.cancelled").count() == 0
    cancel_ok = client.post(
        f"/admin/circulation/loan/cancel/{loan_cancel.pk}/",
        {"csrfmiddlewaretoken": cancel_csrf, "reason": "ошибочная выдача"},
        secure=True,
    )
    assert cancel_ok.status_code == 302
    loan_cancel.refresh_from_db()
    assert loan_cancel.status == Loan.Status.CANCELLED

    # Reverse return: missing CSRF does nothing; valid CSRF succeeds.
    reverse_get = client.get(f"/admin/circulation/loan/reverse-return/{loan.pk}/", secure=True)
    assert reverse_get.status_code == 200
    reverse_csrf = extract_csrf(reverse_get.content.decode())
    assert (
        client.post(
            f"/admin/circulation/loan/reverse-return/{loan.pk}/",
            {"reason": "ошибка"},
            secure=True,
        ).status_code
        == 403
    )
    loan.refresh_from_db()
    assert loan.status == Loan.Status.RETURNED
    assert AuditEvent.objects.filter(action="loan.return_reversal").count() == 0
    reverse_ok = client.post(
        f"/admin/circulation/loan/reverse-return/{loan.pk}/",
        {"csrfmiddlewaretoken": reverse_csrf, "reason": "ошибочный возврат"},
        secure=True,
    )
    assert reverse_ok.status_code == 302
    loan.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert loan.closed_at is None


def test_direct_modeladmin_save_add_delete_blocked_and_inlines_not_mutable() -> None:
    admin_actor = make_admin_actor()
    librarian = make_librarian(admin_actor)
    reader = make_user(username="loans_admin_target_reader")
    loan = issue_loan(librarian, copy=make_book_copy(), reader=reader)
    audit_count = AuditEvent.objects.count()
    client = login_client(librarian)

    assert client.get("/admin/circulation/loan/", secure=True).status_code == 200
    change_get = client.get(f"/admin/circulation/loan/{loan.pk}/change/", secure=True)
    assert change_get.status_code == 200
    change_html = change_get.content.decode()
    assert loan.copy.inventory_number in change_html
    assert 'name="_save"' not in change_html

    change_post = client.post(
        f"/admin/circulation/loan/{loan.pk}/change/",
        {
            "copy": loan.copy_id,
            "reader": loan.reader_id,
            "issued_at": "2026-01-01 00:00:00",
            "due_date": "2030-01-01",
            "status": Loan.Status.RETURNED,
            "closed_at": "2026-01-02 00:00:00",
            "cancellation_reason": "bad",
        },
        secure=True,
    )
    assert change_post.status_code == 403
    loan.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE
    assert loan.closed_at is None
    assert loan.due_date.year != 2030

    add_post = client.post(
        "/admin/circulation/loan/add/",
        {
            "copy": make_book_copy().pk,
            "reader": reader.pk,
            "issued_at": "2026-01-01 00:00:00",
            "due_date": "2030-01-01",
            "status": Loan.Status.ACTIVE,
        },
        secure=True,
    )
    assert add_post.status_code == 403
    assert Loan.objects.count() == 1

    delete_post = client.post(
        f"/admin/circulation/loan/{loan.pk}/delete/", {"post": "yes"}, secure=True
    )
    assert delete_post.status_code == 403
    assert Loan.objects.filter(pk=loan.pk).exists()
    assert AuditEvent.objects.count() == audit_count

    model_admin = admin.site._registry[Loan]
    assert not model_admin.has_add_permission(RequestFactory().post("/admin/"))
    assert not model_admin.has_change_permission(RequestFactory().post("/admin/"))
    assert not model_admin.has_delete_permission(RequestFactory().post("/admin/"))
    assert model_admin.get_inline_instances(RequestFactory().get("/admin/")) == []
    with pytest.raises(PermissionDenied):
        model_admin.save_model(RequestFactory().post("/admin/"), loan, None, True)
    with pytest.raises(PermissionDenied):
        model_admin.delete_model(RequestFactory().post("/admin/"), loan)
    with pytest.raises(PermissionDenied):
        model_admin.save_formset(RequestFactory().post("/admin/"), None, None, True)

    # Superuser cannot bypass guarded actions through direct Loan admin either.
    superuser = make_user(username="loans_superuser", role="admin", is_staff=True)
    superuser.is_superuser = True
    superuser.save(update_fields=["is_superuser"])
    DjangoUserAccessService().assign_role(
        admin_actor,
        int(superuser.pk),
        "admin",
        correlation_id=uuid4(),
    )
    super_client = login_client(superuser)
    super_post = super_client.post(
        f"/admin/circulation/loan/{loan.pk}/change/",
        {
            "status": Loan.Status.RETURNED,
            "due_date": "2030-01-01",
        },
        secure=True,
    )
    assert super_post.status_code == 403
    assert super_client.post("/admin/circulation/loan/add/", {}, secure=True).status_code == 403
    assert (
        super_client.post(
            f"/admin/circulation/loan/{loan.pk}/delete/", {"post": "yes"}, secure=True
        ).status_code
        == 403
    )
    loan.refresh_from_db()
    assert loan.status == Loan.Status.ACTIVE


def test_require_operator_denies_reader_without_current_role() -> None:
    reader = make_user(username="loans_permission_helper_reader", role="reader")
    with pytest.raises(PermissionDenied):
        require_operator(reader)
    staff_reader = make_staff_reader_with_loan_permissions()
    with pytest.raises(PermissionDenied):
        require_operator(staff_reader)


def test_admin_and_librarian_can_open_guarded_screens() -> None:
    admin_actor = make_admin_actor()
    librarian = make_librarian(admin_actor)
    reader = make_user(username="loans_screens_reader")
    loan = make_loan(
        copy=make_book_copy(),
        reader=reader,
        due_date=None,
    )
    # Loan is read-only in admin; actions are available as links/forms.
    for user in (admin_actor, librarian):
        client = login_client(user)
        for path in (
            "/admin/circulation/loan/issue/",
            "/admin/circulation/loan/reader-lookup/",
            "/admin/circulation/loan/active/",
            "/admin/circulation/loan/overdue/",
            f"/admin/circulation/loan/return/{loan.pk}/",
            f"/admin/circulation/loan/lost/{loan.pk}/",
            f"/admin/circulation/loan/cancel/{loan.pk}/",
            "/admin/circulation/loan/",
            f"/admin/circulation/loan/{loan.pk}/change/",
        ):
            response = client.get(path, secure=True)
            assert response.status_code == 200, (user.username, path, response.status_code)
        detail_html = client.get(
            f"/admin/circulation/loan/{loan.pk}/change/", secure=True
        ).content.decode()
        assert f"/admin/circulation/loan/return/{loan.pk}/" in detail_html
        assert "Оформить возврат" in detail_html
        # Direct saving is never offered on the read-only detail.
        assert 'name="_save"' not in detail_html
    # Service actor is the request user and audit carries actor/entity.
    assert loan.status == Loan.Status.ACTIVE
    # Keep the setup unmodified; active/overdue screens render rows.
    active_html = (
        login_client(librarian).get("/admin/circulation/loan/active/", secure=True).content.decode()
    )
    assert reader.username in active_html
