from __future__ import annotations

from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_GET

from accounts.access import jwt_login_required, jwt_role_required


@require_GET
def csrf_probe_view(request: HttpRequest) -> HttpResponse:
    return HttpResponse("probe-ok")


@require_GET
@jwt_login_required
def login_probe_view(request: HttpRequest) -> HttpResponse:
    return HttpResponse("login-probe-ok")


@require_GET
@jwt_role_required("librarian", "admin")
def librarian_probe_view(request: HttpRequest) -> HttpResponse:
    return HttpResponse("librarian-probe-ok")
