from __future__ import annotations

from uuid import uuid4

import pytest
from django.contrib.auth.models import Group, Permission

from accounts.access import get_user_role, has_role
from accounts.models import User, UserRole
from accounts.services import DjangoUserAccessService
from audit.models import AuditEvent
from tests.factories import make_user

pytestmark = pytest.mark.integration


def _permission_pairs(user: User) -> set[tuple[str, str]]:
    fresh = User.objects.get(pk=user.pk)
    return {
        (str(app_label), str(codename))
        for app_label, codename in fresh.user_permissions.values_list(
            "content_type__app_label", "codename"
        )
    }


@pytest.mark.django_db
def test_assign_role_synchronizes_staff_groups_and_permissions_atomically() -> None:
    admin = make_user(username="sync_admin", role="admin", is_staff=True)
    target = make_user(username="sync_target", role="reader", is_staff=True)
    manual_group = Group.objects.create(name="manual-extra-group")
    target.groups.add(manual_group)
    manual_perm = Permission.objects.get(
        content_type__app_label="audit",
        content_type__model="auditevent",
        codename="delete_auditevent",
    )
    target.user_permissions.add(manual_perm)
    service = DjangoUserAccessService()

    service.assign_role(admin, int(target.pk), "librarian", correlation_id=uuid4())
    target.refresh_from_db()
    assert target.is_staff is True
    assert target.groups.count() == 0
    librarian_perms = _permission_pairs(target)
    assert ("catalog", "add_book") in librarian_perms
    assert ("catalog", "change_bookcopy") in librarian_perms
    assert ("circulation", "change_loan") in librarian_perms
    assert ("audit", "view_auditevent") in librarian_perms
    assert ("audit", "delete_auditevent") not in librarian_perms
    assert ("catalog", "delete_book") not in librarian_perms
    assert ("accounts", "change_userrole") not in librarian_perms

    service.assign_role(admin, int(target.pk), "admin", correlation_id=uuid4())
    target.refresh_from_db()
    assert target.is_staff is True
    assert target.groups.count() == 0
    admin_perms = _permission_pairs(target)
    assert ("accounts", "change_userrole") in admin_perms
    assert ("catalog", "add_book") in admin_perms
    assert ("circulation", "change_loan") in admin_perms
    assert ("audit", "view_auditevent") in admin_perms
    assert ("audit", "add_auditevent") not in admin_perms
    assert ("audit", "change_auditevent") not in admin_perms
    assert ("audit", "delete_auditevent") not in admin_perms
    assert ("catalog", "delete_book") not in admin_perms

    service.assign_role(admin, int(target.pk), "reader", correlation_id=uuid4())
    target.refresh_from_db()
    assert target.is_staff is False
    assert target.groups.count() == 0
    assert target.user_permissions.count() == 0
    assert UserRole.objects.get(pk=target.pk).role == "reader"
    events = list(
        AuditEvent.objects.filter(action="user.roles_changed")
        .order_by("occurred_at", "id")
        .values_list("payload", flat=True)
    )
    assert events == [
        {"roles_before": ["reader"], "roles_after": ["librarian"]},
        {"roles_before": ["librarian"], "roles_after": ["admin"]},
        {"roles_before": ["admin"], "roles_after": ["reader"]},
    ]


@pytest.mark.django_db
def test_same_role_sync_repairs_manual_drift_without_fake_role_event() -> None:
    admin = make_user(username="repair_admin", role="admin", is_staff=True)
    target = make_user(username="repair_reader", role="reader", is_staff=True)
    group = Group.objects.create(name="drift-group")
    target.groups.add(group)
    target.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="catalog",
            content_type__model="book",
            codename="add_book",
        )
    )
    service = DjangoUserAccessService()

    service.assign_role(admin, int(target.pk), "reader", correlation_id=uuid4())
    target.refresh_from_db()
    assert target.is_staff is False
    assert target.groups.count() == 0
    assert target.user_permissions.count() == 0
    assert AuditEvent.objects.filter(action="user.roles_changed").count() == 0


@pytest.mark.django_db
def test_permission_checks_keep_using_user_role_even_when_db_flags_drift() -> None:
    # Defense-in-depth: UserRole remains authoritative for application routes;
    # manual infrastructure drift must not grant a role it does not have.
    reader_with_staff_flag = make_user(
        username="drifted_staff_reader", role="reader", is_staff=True
    )
    librarian_without_staff_flag = make_user(
        username="drifted_librarian", role="librarian", is_staff=False
    )
    assert reader_with_staff_flag.is_staff is True
    assert get_user_role(reader_with_staff_flag) == "reader"
    assert not has_role(reader_with_staff_flag, "librarian", "admin")
    assert has_role(librarian_without_staff_flag, "librarian")
    assert not librarian_without_staff_flag.is_staff
