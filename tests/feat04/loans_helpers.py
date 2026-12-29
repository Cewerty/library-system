from __future__ import annotations

import re
from datetime import date
from uuid import uuid4

from django.contrib.auth.models import Permission
from django.test import Client

from accounts.models import User
from accounts.services import DjangoUserAccessService
from catalog.models import BookCopy
from circulation.models import Loan
from circulation.queries import default_due_date
from circulation.services import CirculationService
from tests.factories import make_user

CSRF_INPUT_RE = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')
IDEMPOTENCY_INPUT_RE = re.compile(r'name="idempotency_key" value="([^"]+)"')


def extract_csrf(html: str) -> str:
    match = CSRF_INPUT_RE.search(html)
    assert match is not None, "CSRF hidden input is missing"
    return match.group(1)


def extract_idempotency_key(html: str) -> str:
    match = IDEMPOTENCY_INPUT_RE.search(html)
    assert match is not None, "idempotency_key hidden input is missing"
    return match.group(1)


def make_admin_actor(username: str = "loans_admin_actor") -> User:
    admin = make_user(username=username, role="admin", is_staff=True)
    DjangoUserAccessService().assign_role(
        admin,
        int(admin.pk),
        "admin",
        correlation_id=uuid4(),
    )
    admin.refresh_from_db()
    return admin


def make_librarian(admin: User, username: str = "loans_librarian_actor") -> User:
    librarian = make_user(username=username, role="reader", is_staff=False)
    DjangoUserAccessService().assign_role(
        admin,
        int(librarian.pk),
        "librarian",
        correlation_id=uuid4(),
    )
    librarian.refresh_from_db()
    return librarian


def make_staff_reader_with_loan_permissions(
    username: str = "loans_staff_reader",
) -> User:
    reader = make_user(username=username, role="reader", is_staff=True)
    permissions = Permission.objects.filter(
        content_type__app_label="circulation",
        codename__in=["view_loan", "add_loan", "change_loan"],
    )
    reader.user_permissions.add(*permissions)
    reader.refresh_from_db()
    return reader


def staff_client(user: User, *, enforce_csrf: bool = False) -> Client:
    return Client(
        enforce_csrf_checks=enforce_csrf,
        HTTP_REFERER="https://testserver/admin/",
    )


def login_client(user: User, *, enforce_csrf: bool = False) -> Client:
    from accounts.admin_site import ADMIN_AUTH_VERSION_SESSION_KEY

    client = staff_client(user, enforce_csrf=enforce_csrf)
    client.force_login(user)
    session = client.session
    session[ADMIN_AUTH_VERSION_SESSION_KEY] = user.auth_version
    session.save()
    return client


def issue_loan(
    actor: User,
    *,
    copy: BookCopy,
    reader: User,
    due_date: date | None = None,
) -> Loan:
    return CirculationService().issue_loan(
        actor,
        reader_id=int(reader.pk),
        copy_id=int(copy.pk),
        due_date=due_date or default_due_date(),
        correlation_id=uuid4(),
    )
