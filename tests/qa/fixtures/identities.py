from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import Group, Permission

from accounts.models import User, UserRole

SYNTHETIC_PASSWORD = "synthetic-qa-password-2026"

_READ_WRITE = ("view", "add", "change")
_ROLE_PERMISSION_MAP: dict[str, dict[tuple[str, str], tuple[str, ...]]] = {
    UserRole.Role.READER.value: {},
    UserRole.Role.LIBRARIAN.value: {
        ("catalog", "author"): _READ_WRITE,
        ("catalog", "category"): _READ_WRITE,
        ("catalog", "book"): _READ_WRITE,
        ("catalog", "bookcopy"): _READ_WRITE,
        ("circulation", "loan"): _READ_WRITE,
        ("audit", "auditevent"): ("view",),
    },
    UserRole.Role.ADMIN.value: {
        ("accounts", "user"): ("view", "change"),
        ("accounts", "userrole"): _READ_WRITE,
        ("accounts", "refreshsession"): ("view",),
        ("accounts", "recoverycode"): ("view",),
        ("catalog", "author"): _READ_WRITE,
        ("catalog", "category"): _READ_WRITE,
        ("catalog", "book"): _READ_WRITE,
        ("catalog", "bookcopy"): _READ_WRITE,
        ("circulation", "loan"): _READ_WRITE,
        ("circulation", "returnidempotencyrecord"): ("view",),
        ("audit", "auditevent"): ("view",),
    },
}

# Codes from the QA scenario matrix:
# AN anonymous, R1/R2 readers, L/L2 librarians, A admin, SU superuser,
# X inactive reader, NR active user without a UserRole row.
# M1-M5 are deliberately inconsistent DB states written without application
# services to verify defense-in-depth on the next read/authorization check:
#   M1 reader + is_staff + extra group/delete_auditevent permission
#   M2 librarian + is_staff=False + no permissions
#   M3 admin + is_staff=False + no permissions
#   M4 no UserRole + is_staff + manual permissions/group
#   M5 superuser + is_staff + no UserRole row


@lru_cache(maxsize=1)
def _synthetic_password_hash() -> str:
    return make_password(SYNTHETIC_PASSWORD)


@dataclass(frozen=True, slots=True)
class QaIdentities:
    anonymous: None
    r1: User
    r2: User
    librarian: User
    librarian2: User
    admin: User
    superuser: User
    inactive: User
    no_role: User
    m1: User
    m2: User
    m3: User
    m4: User
    m5: User

    @property
    def by_code(self) -> dict[str, User | None]:
        return {
            "AN": self.anonymous,
            "R1": self.r1,
            "R2": self.r2,
            "L": self.librarian,
            "L2": self.librarian2,
            "A": self.admin,
            "SU": self.superuser,
            "X": self.inactive,
            "NR": self.no_role,
            "M1": self.m1,
            "M2": self.m2,
            "M3": self.m3,
            "M4": self.m4,
            "M5": self.m5,
        }


def _new_user(
    username: str,
    *,
    is_active: bool = True,
    is_staff: bool = False,
    is_superuser: bool = False,
) -> User:
    user = User(
        username=username,
        first_name="QA",
        last_name="Identity",
        patronymic="",
        faculty="QA Faculty",
        group="QA-1",
        is_active=is_active,
        is_staff=is_staff,
        is_superuser=is_superuser,
        password=_synthetic_password_hash(),
    )
    user.save()
    return user


def _sync_role_infrastructure(user: User, role: str) -> None:
    is_staff = role in {UserRole.Role.LIBRARIAN.value, UserRole.Role.ADMIN.value}
    if user.is_staff != is_staff:
        User.objects.filter(pk=user.pk).update(is_staff=is_staff)
        user.refresh_from_db()
    user.groups.clear()
    mapping = _ROLE_PERMISSION_MAP.get(role, {})
    permissions: list[Permission] = []
    for (app_label, model), actions in mapping.items():
        permissions.extend(
            Permission.objects.filter(
                content_type__app_label=app_label,
                content_type__model=model,
                codename__in=[f"{action}_{model}" for action in actions],
            )
        )
    user.user_permissions.set(permissions)


def _consistent_user(
    username: str,
    role: str,
    *,
    is_active: bool = True,
    is_superuser: bool = False,
) -> User:
    user = _new_user(username, is_active=is_active)
    UserRole.objects.create(user=user, role=role)
    _sync_role_infrastructure(user, role)
    if is_superuser:
        User.objects.filter(pk=user.pk).update(is_superuser=True)
        user.refresh_from_db()
    return user


def _permission(app_label: str, model: str, codename: str) -> Permission:
    return Permission.objects.get(
        content_type__app_label=app_label,
        content_type__model=model,
        codename=codename,
    )


def create_identities() -> QaIdentities:
    """Create synthetic identities, including direct-ORM drifted M1-M5 states."""

    r1 = _consistent_user("qa_reader_1", UserRole.Role.READER)
    r2 = _consistent_user("qa_reader_2", UserRole.Role.READER)
    librarian = _consistent_user("qa_librarian", UserRole.Role.LIBRARIAN)
    librarian2 = _consistent_user("qa_librarian_2", UserRole.Role.LIBRARIAN)
    admin = _consistent_user("qa_admin", UserRole.Role.ADMIN)
    superuser = _consistent_user(
        "qa_superuser",
        UserRole.Role.ADMIN,
        is_superuser=True,
    )
    inactive = _consistent_user(
        "qa_inactive_reader",
        UserRole.Role.READER,
        is_active=False,
    )
    no_role = _new_user("qa_no_role")

    # M1: reader with manual staff flag, group and forbidden audit permission.
    m1 = _new_user("qa_m1_reader_staff")
    UserRole.objects.create(user=m1, role=UserRole.Role.READER)
    User.objects.filter(pk=m1.pk).update(is_staff=True)
    m1.refresh_from_db()
    m1.groups.add(Group.objects.create(name="qa-m1-extra-group"))
    m1.user_permissions.add(_permission("audit", "auditevent", "delete_auditevent"))

    # M2: librarian role with missing staff flag and permissions.
    m2 = _new_user("qa_m2_librarian_no_staff")
    UserRole.objects.create(user=m2, role=UserRole.Role.LIBRARIAN)

    # M3: admin role with missing staff flag and permissions.
    m3 = _new_user("qa_m3_admin_no_staff")
    UserRole.objects.create(user=m3, role=UserRole.Role.ADMIN)

    # M4: no UserRole but manual staff flag, group and permissions.
    m4 = _new_user("qa_m4_staff_no_role", is_staff=True)
    m4.groups.add(Group.objects.create(name="qa-m4-extra-group"))
    m4.user_permissions.add(
        _permission("catalog", "book", "add_book"),
        _permission("audit", "auditevent", "view_auditevent"),
    )

    # M5: superuser/staff without a UserRole row.
    m5 = _new_user("qa_m5_superuser_no_role", is_staff=True, is_superuser=True)

    return QaIdentities(
        anonymous=None,
        r1=r1,
        r2=r2,
        librarian=librarian,
        librarian2=librarian2,
        admin=admin,
        superuser=superuser,
        inactive=inactive,
        no_role=no_role,
        m1=m1,
        m2=m2,
        m3=m3,
        m4=m4,
        m5=m5,
    )
