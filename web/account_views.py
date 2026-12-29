from __future__ import annotations

import logging
from typing import Any

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils.cache import patch_vary_headers
from django.views.decorators.http import require_GET

from accounts.access import get_request_jwt_user, get_user_role, jwt_login_required
from circulation.contracts import OwnLoanView
from circulation.queries import own_loans

logger = logging.getLogger(__name__)

ROLE_LABELS = {
    "reader": "Читатель",
    "librarian": "Библиотекарь",
    "admin": "Администратор",
}


def _is_htmx(request: HttpRequest) -> bool:
    return bool(getattr(request, "htmx", False))


def _no_store(response: HttpResponse) -> HttpResponse:
    response["Cache-Control"] = "no-store"
    return response


def _partition_loans(
    loans: list[OwnLoanView],
) -> tuple[list[OwnLoanView], list[OwnLoanView], list[OwnLoanView]]:
    active = [loan for loan in loans if loan.status == "ACTIVE" and not loan.is_overdue]
    overdue = [loan for loan in loans if loan.is_overdue]
    history = [loan for loan in loans if loan.status != "ACTIVE"]
    return active, overdue, history


def _load_account_context(request: HttpRequest) -> dict[str, Any]:
    user = get_request_jwt_user(request)
    if user is None:
        return {"user_is_missing": True}
    loans_error = False
    loans: list[OwnLoanView] = []
    try:
        loans = list(own_loans(int(user.pk)))
    except Exception as exc:  # Data source unavailable -> controlled error state, no PII.
        logger.warning("Account loans query failed: %s", type(exc).__name__)
        loans_error = True
    active, overdue, history = _partition_loans(loans)
    role = get_user_role(user)
    return {
        "user_is_missing": False,
        "profile_user": user,
        "ui_role": role or "reader",
        "ui_username": str(user.username),
        "nav_active": "account",
        "profile_role_label": ROLE_LABELS.get(role or "", "Читатель"),
        "loans_error": loans_error,
        "active_loans": active,
        "overdue_loans": overdue,
        "history_loans": history,
        "active_count": len(active),
        "overdue_count": len(overdue),
        "history_count": len(history),
        "total_count": len(loans),
    }


@require_GET
@jwt_login_required
def account_dashboard_view(request: HttpRequest) -> HttpResponse:
    context = _load_account_context(request)
    response = render(request, "web/account/dashboard.html", context)
    patch_vary_headers(response, ["HX-Request"])
    return _no_store(response)


@require_GET
@jwt_login_required
def account_loans_view(request: HttpRequest) -> HttpResponse:
    context = _load_account_context(request)
    template_name = "web/account/_loans.html" if _is_htmx(request) else "web/account/dashboard.html"
    response = render(request, template_name, context)
    patch_vary_headers(response, ["HX-Request"])
    return _no_store(response)
