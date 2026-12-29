from __future__ import annotations

from typing import Any

from django.db import DatabaseError
from django.http import HttpRequest

from accounts.access import get_request_jwt_user, get_user_role
from accounts.cookies import ACCESS_COOKIE_NAME


def jwt_navigation(request: HttpRequest) -> dict[str, Any]:
    """Expose authenticated JWT user/role to shared navigation on public pages.

    Admin routes use the isolated Django staff session contour and must never
    read JWT cookies here. Anonymous requests without an access cookie return
    immediately with zero database queries.
    """

    if request.path.startswith("/admin/"):
        return {}
    if ACCESS_COOKIE_NAME not in request.COOKIES and getattr(request, "jwt_user", None) is None:
        return {}
    try:
        user = get_request_jwt_user(request)
    except DatabaseError:
        return {}
    if user is None:
        return {}
    role = get_user_role(user) or "reader"
    return {
        "ui_role": role,
        "ui_username": str(user.username),
    }
