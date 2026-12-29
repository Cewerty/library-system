from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from django.contrib.auth.models import Group, Permission

from accounts.admin import StaffUserAdmin, StaffUserRoleAdmin
from accounts.models import User, UserRole
from accounts.services import DjangoUserAccessService
from tests.factories import make_user
from tests.feat01.helpers import VALID_PASSWORD, secure_client
from tests.feat04.staff_helper import (
    admin_csrf,
    login_admin,
    make_admin,
)
from tests.feat04.staff_helper import staff_env as _staff_env_fixture

_ = _staff_env_fixture

pytestmark = pytest.mark.integration


def _make_superuser(username: str) -> User:
    user = make_admin(username)
    user.is_superuser = True
    user.save(update_fields=["is_superuser"])
    return user


@pytest.mark.django_db
@pytest.mark.parametrize("as_superuser", [False, True])
def test_direct_password_change_routes_are_disabled_even_for_superuser(
    staff_env: Any,
    as_superuser: bool,
) -> None:
    admin = _make_superuser("super_pw") if as_superuser else make_admin("admin_pw")
    target = make_user(username="pw_target", role="reader", password=VALID_PASSWORD)
    old_hash = target.password
    client = secure_client(enforce_csrf_checks=True)
    login_admin(client, username=admin.username)
    token = admin_csrf(client)

    for path in (
        "/admin/password_change/",
        "/admin/password_change/done/",
        f"/admin/accounts/user/{target.pk}/password/",
    ):
        get_response = client.get(path, secure=True)
        assert get_response.status_code == 403
        post_response = client.post(
            path,
            {
                "old_password": VALID_PASSWORD,
                "new_password1": "совсем новый пароль 2026",
                "new_password2": "совсем новый пароль 2026",
                "password": "совсем новый пароль 2026",
                "csrfmiddlewaretoken": token,
            },
            secure=True,
        )
        assert post_response.status_code == 403
    target.refresh_from_db()
    admin.refresh_from_db()
    assert target.password == old_hash
    assert target.check_password(VALID_PASSWORD)
    assert admin.check_password(VALID_PASSWORD)
    assert not admin.check_password("совсем новый пароль 2026")


@pytest.mark.django_db
@pytest.mark.parametrize("as_superuser", [False, True])
def test_direct_user_add_change_delete_and_sensitive_fields_are_blocked(
    staff_env: Any,
    as_superuser: bool,
) -> None:
    admin = _make_superuser("super_user") if as_superuser else make_admin("admin_user")
    target = make_user(username="direct_target", role="reader", password=VALID_PASSWORD)
    another = make_user(username="direct_other", role="reader", password=VALID_PASSWORD)
    group = Group.objects.create(name="manual-bypass-group")
    perm = Permission.objects.get(
        content_type__app_label="catalog",
        content_type__model="book",
        codename="change_book",
    )
    client = secure_client(enforce_csrf_checks=True)
    login_admin(client, username=admin.username)
    token = admin_csrf(client)
    users_before = User.objects.count()
    old_password_hash = target.password
    old_role = UserRole.objects.get(pk=target.pk).role

    assert client.get("/admin/accounts/user/add/", secure=True).status_code == 403
    add = client.post(
        "/admin/accounts/user/add/",
        {
            "username": "bypass_created",
            "password1": "обходной пароль 2026",
            "password2": "обходной пароль 2026",
            "first_name": "Обход",
            "last_name": "Создание",
            "faculty": "Факультет",
            "group": "Группа",
            "is_staff": "on",
            "is_superuser": "on",
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert add.status_code == 403
    assert User.objects.count() == users_before
    assert not User.objects.filter(username="bypass_created").exists()

    change_url = f"/admin/accounts/user/{target.pk}/change/"
    change_post = client.post(
        change_url,
        {
            "username": target.username,
            "first_name": "Изменено",
            "last_name": "Изменено",
            "faculty": "Факультет",
            "group": "Группа",
            "is_active": "on",
            "is_staff": "on",
            "is_superuser": "on",
            "groups": [str(group.pk)],
            "user_permissions": [str(perm.pk)],
            "password": "совсем новый пароль 2026",
            "role": "admin",
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert change_post.status_code == 403
    target.refresh_from_db()
    assert target.first_name == "Анна"
    assert target.last_name == "Соколова"
    assert target.is_staff is False
    assert target.is_superuser is False
    assert target.groups.count() == 0
    assert target.user_permissions.count() == 0
    assert target.password == old_password_hash
    assert UserRole.objects.get(pk=target.pk).role == old_role == "reader"

    delete_get = client.get(f"/admin/accounts/user/{target.pk}/delete/", secure=True)
    assert delete_get.status_code == 403
    delete_post = client.post(
        f"/admin/accounts/user/{target.pk}/delete/",
        {"post": "yes", "csrfmiddlewaretoken": token},
        secure=True,
    )
    assert delete_post.status_code == 403
    assert User.objects.filter(pk=target.pk).exists()
    assert User.objects.filter(pk=another.pk).exists()

    # No inline formsets/password routes exist on the accounts admins.
    assert not StaffUserAdmin.inlines
    assert not StaffUserRoleAdmin.inlines
    assert not hasattr(StaffUserAdmin, "change_password_form")


@pytest.mark.django_db
@pytest.mark.parametrize("as_superuser", [False, True])
def test_direct_userrole_editing_add_delete_and_delete_selected_blocked(
    staff_env: Any,
    as_superuser: bool,
) -> None:
    admin = _make_superuser("super_role") if as_superuser else make_admin("admin_role")
    target = make_user(username="role_target", role="reader", password=VALID_PASSWORD)
    client = secure_client(enforce_csrf_checks=True)
    login_admin(client, username=admin.username)
    token = admin_csrf(client)
    change_url = f"/admin/accounts/userrole/{target.pk}/change/"

    # Changelist is viewable by admin but has no destructive actions.
    changelist = client.get("/admin/accounts/userrole/", secure=True)
    assert changelist.status_code == 200
    changelist_html = changelist.content.decode()
    assert "delete_selected" not in changelist_html

    assert client.get("/admin/accounts/userrole/add/", secure=True).status_code == 403
    add = client.post(
        "/admin/accounts/userrole/add/",
        {
            "user": str(target.pk),
            "role": "admin",
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert add.status_code == 403
    assert UserRole.objects.get(pk=target.pk).role == "reader"
    assert UserRole.objects.count() == 2

    change_get = client.get(change_url, secure=True)
    assert change_get.status_code == 200
    change_post = client.post(
        change_url,
        {"user": str(target.pk), "role": "admin", "csrfmiddlewaretoken": token},
        secure=True,
    )
    assert change_post.status_code == 403
    assert UserRole.objects.get(pk=target.pk).role == "reader"

    delete_get = client.get(f"/admin/accounts/userrole/{target.pk}/delete/", secure=True)
    assert delete_get.status_code == 403
    delete_post = client.post(
        f"/admin/accounts/userrole/{target.pk}/delete/",
        {"post": "yes", "csrfmiddlewaretoken": token},
        secure=True,
    )
    assert delete_post.status_code == 403
    assert UserRole.objects.filter(pk=target.pk).exists()

    action_post = client.post(
        "/admin/accounts/userrole/",
        {
            "action": "delete_selected",
            "_selected_action": [str(target.pk)],
            "post": "yes",
            "csrfmiddlewaretoken": token,
        },
        secure=True,
    )
    assert action_post.status_code in (200, 302, 400)
    assert UserRole.objects.filter(pk=target.pk).exists()
    assert UserRole.objects.get(pk=target.pk).role == "reader"


@pytest.mark.django_db
def test_group_and_auth_user_password_admin_routes_are_unavailable_even_superuser(
    staff_env: Any,
) -> None:
    admin = _make_superuser("super_group")
    target = make_user(username="group_target", role="reader", password=VALID_PASSWORD)
    client = secure_client()
    login_admin(client, username=admin.username)
    for path in (
        "/admin/auth/group/",
        "/admin/auth/group/add/",
        f"/admin/auth/group/{Group.objects.create(name='x').pk}/change/",
        "/admin/auth/user/",
        f"/admin/auth/user/{target.pk}/password/",
    ):
        response = client.get(path, secure=True)
        assert response.status_code == 404
    assert Group.objects.count() == 1


@pytest.mark.django_db
def test_account_mutations_require_csrf_via_direct_post(staff_env: Any) -> None:
    admin = make_admin("admin_csrf_actions")
    target = make_user(username="csrf_reader", role="reader", password=VALID_PASSWORD)
    client = secure_client(enforce_csrf_checks=True)
    login_admin(client, username=admin.username)

    assign_no_csrf = client.post(
        f"/admin/accounts/user/{target.pk}/assign-role/",
        {"role": "admin"},
        secure=True,
    )
    assert assign_no_csrf.status_code == 403
    deactivate_no_csrf = client.post(
        f"/admin/accounts/user/{target.pk}/deactivate/",
        {"confirm": "yes"},
        secure=True,
    )
    assert deactivate_no_csrf.status_code == 403
    target.refresh_from_db()
    assert target.is_active is True
    assert UserRole.objects.get(pk=target.pk).role == "reader"

    token = admin_csrf(client)
    csrf_ok = client.post(
        f"/admin/accounts/user/{target.pk}/assign-role/",
        {"role": "librarian", "csrfmiddlewaretoken": token},
        secure=True,
    )
    assert csrf_ok.status_code == 302
    target.refresh_from_db()
    assert UserRole.objects.get(pk=target.pk).role == "librarian"


@pytest.mark.django_db
def test_tampered_session_without_accepted_auth_version_cannot_use_admin(
    staff_env: Any,
) -> None:
    admin = make_admin("admin_tamper")
    client = secure_client()
    client.force_login(admin)
    assert client.get("/admin/", secure=True).status_code == 302
    assert client.get("/admin/accounts/user/", secure=True).status_code == 302
    assert client.get("/admin/accounts/user/recovery-code/", secure=True).status_code == 302
    # Directly constructing session data without auth_version/hash still fails.
    session = client.session
    session["_auth_user_id"] = str(admin.pk)
    session["_auth_user_backend"] = "django.contrib.auth.backends.ModelBackend"
    session.save()
    assert client.get("/admin/", secure=True).status_code == 302


@pytest.mark.django_db
def test_direct_route_for_reader_force_session_is_denied(staff_env: Any) -> None:
    admin = make_admin("admin_reader_probe")
    reader = make_user(username="reader_force", role="reader", password=VALID_PASSWORD)
    # Maintain a valid admin role check helper to ensure test user setup is fresh.
    DjangoUserAccessService().assign_role(
        admin,
        int(reader.pk),
        "reader",
        correlation_id=uuid4(),
    )
    reader_client = secure_client()
    reader_client.force_login(reader)
    assert reader_client.get("/admin/accounts/user/", secure=True).status_code == 302
    assert reader_client.get("/admin/accounts/user/recovery-code/", secure=True).status_code == 302
    # Anonymous cannot reach the staff recovery form either.
    anonymous = secure_client()
    response = anonymous.get("/admin/accounts/user/recovery-code/", secure=True)
    assert response.status_code == 302
    assert "/admin/login/" in response["Location"]
