from __future__ import annotations

import contextlib
from typing import Any

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.middleware.csrf import rotate_token
from django.shortcuts import redirect, render
from django.utils.cache import patch_vary_headers
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST

from accounts.access import (
    GENERIC_LOGIN_FAILED,
    LOGOUT_MESSAGE,
    RECOVERY_COMPLETED_MESSAGE,
    REGISTERED_MESSAGE,
    landing_url_for_user,
    login_url,
)
from accounts.cookies import (
    REFRESH_COOKIE_NAME,
    clear_auth_cookies,
    set_auth_cookies,
)
from accounts.errors import (
    InactiveUserError,
    InvalidRecoveryCodeError,
    InvalidTokenError,
    PasswordPolicyError,
    RegistrationError,
    UsernameTakenError,
)
from accounts.forms import LoginForm, RecoveryForm, RegistrationForm
from accounts.middleware import AUTH_ATTEMPT_CONSUMED_ATTR
from accounts.models import CollegeDivision, CollegeGroup
from accounts.runtime import get_identity_adapter, get_token_service
from accounts.services import redeem_recovery_code, register_user
from config.logging import current_correlation_id


def _is_htmx(request: HttpRequest) -> bool:
    return bool(getattr(request, "htmx", False))


def _no_store(response: HttpResponse) -> HttpResponse:
    response["Cache-Control"] = "no-store"
    return response


def _render_auth(
    request: HttpRequest,
    full_template: str,
    partial_template: str,
    context: dict[str, Any],
    *,
    status: int = 200,
) -> HttpResponse:
    template_name = partial_template if _is_htmx(request) else full_template
    response = render(request, template_name, context, status=status)
    patch_vary_headers(response, ["HX-Request"])
    return _no_store(response)


def _htmx_redirect(url: str) -> HttpResponse:
    response = HttpResponse(status=200)
    response["HX-Redirect"] = url
    return _no_store(response)


def _attempt_marker_ok(request: HttpRequest, kind: str) -> bool:
    return getattr(request, AUTH_ATTEMPT_CONSUMED_ATTR, None) == kind


def _service_unavailable(request: HttpRequest) -> HttpResponse:
    return _no_store(render(request, "accounts/service_unavailable.html", status=503))


def _safe_next(request: HttpRequest, candidate: str | None) -> str | None:
    if not candidate:
        return None
    if url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return None


def _directory_suggestions() -> tuple[tuple[str, ...], tuple[str, ...], list[dict[str, str]]]:
    try:
        divisions = tuple(
            CollegeDivision.objects.filter(is_active=True)
            .order_by("name", "id")
            .values_list("name", flat=True)
        )
        group_rows = list(
            CollegeGroup.objects.filter(is_active=True)
            .select_related("division")
            .order_by("name", "id")
            .values_list("name", "division__name")
        )
    except DatabaseError:
        return (), (), []
    groups = tuple(name for name, _ in group_rows)
    group_entries = [{"name": name, "division": div_name or ""} for name, div_name in group_rows]
    return divisions, groups, group_entries


@require_http_methods(["GET", "POST"])
def register_view(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        if not _attempt_marker_ok(request, "registration"):
            return _service_unavailable(request)
        form = RegistrationForm(request.POST)
        if form.is_valid():
            cleaned = form.cleaned_data
            try:
                register_user(
                    username=str(cleaned["username"]),
                    first_name=str(cleaned["first_name"]),
                    last_name=str(cleaned["last_name"]),
                    patronymic=str(cleaned.get("patronymic", "")),
                    faculty=str(cleaned["faculty"]),
                    group=str(cleaned["group"]),
                    password=str(cleaned["password"]),
                    correlation_id=current_correlation_id(),
                )
            except UsernameTakenError as exc:
                form.add_error("username", str(exc))
            except PasswordPolicyError as exc:
                form.add_error("password", ValidationError(list(exc.messages)))
            except RegistrationError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, REGISTERED_MESSAGE)
                target = login_url()
                if _is_htmx(request):
                    return _htmx_redirect(target)
                return _no_store(redirect(target))
    else:
        form = RegistrationForm()
    divisions, groups, group_entries = _directory_suggestions()
    context: dict[str, Any] = {
        "form": form,
        "college_divisions": divisions,
        "college_groups": groups,
        "college_group_entries": group_entries,
    }
    return _render_auth(
        request,
        "accounts/register.html",
        "accounts/partials/_register_form.html",
        context,
    )


@require_http_methods(["GET", "POST"])
def login_view(request: HttpRequest) -> HttpResponse:
    raw_next = request.POST.get("next") if request.method == "POST" else request.GET.get("next")
    next_url = _safe_next(request, raw_next)
    if request.method == "POST":
        if not _attempt_marker_ok(request, "login"):
            return _service_unavailable(request)
        form = LoginForm(request.POST)
        if form.is_valid():
            username = str(form.cleaned_data["username"])
            password = str(form.cleaned_data["password"])
            user = get_identity_adapter().authenticate(username=username, password=password)
            if user is None:
                form.add_error(None, GENERIC_LOGIN_FAILED)
            else:
                try:
                    pair = get_token_service().issue_session(user)
                except InactiveUserError, InvalidTokenError:
                    form.add_error(None, GENERIC_LOGIN_FAILED)
                else:
                    target = next_url or landing_url_for_user(user)
                    rotate_token(request)
                    response = _htmx_redirect(target) if _is_htmx(request) else redirect(target)
                    set_auth_cookies(response, pair)
                    return _no_store(response)
    else:
        form = LoginForm(initial={"next": next_url or ""})
    context: dict[str, Any] = {"form": form, "next": next_url or ""}
    return _render_auth(
        request,
        "accounts/login.html",
        "accounts/partials/_login_form.html",
        context,
    )


@require_POST
def refresh_view(request: HttpRequest) -> HttpResponse:
    refresh_token = request.COOKIES.get(REFRESH_COOKIE_NAME)
    if not refresh_token:
        return _no_store(JsonResponse({"detail": "unauthorized"}, status=401))
    try:
        pair = get_token_service().rotate_refresh(refresh_token)
    except InvalidTokenError:
        response = JsonResponse({"detail": "unauthorized"}, status=401)
        clear_auth_cookies(response)
        return _no_store(response)
    response = JsonResponse({"ok": True})
    set_auth_cookies(response, pair)
    return _no_store(response)


@require_POST
def logout_view(request: HttpRequest) -> HttpResponse:
    refresh_token = request.COOKIES.get(REFRESH_COOKIE_NAME)
    if refresh_token:
        with contextlib.suppress(InvalidTokenError):
            get_token_service().revoke_session(refresh_token)
    messages.success(request, LOGOUT_MESSAGE)
    response = HttpResponseRedirect(login_url())
    clear_auth_cookies(response)
    return _no_store(response)


@require_http_methods(["GET", "POST"])
def recovery_view(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        if not _attempt_marker_ok(request, "recovery"):
            return _service_unavailable(request)
        form = RecoveryForm(request.POST)
        if form.is_valid():
            cleaned = form.cleaned_data
            try:
                redeem_recovery_code(
                    str(cleaned["code"]),
                    str(cleaned["password"]),
                    correlation_id=current_correlation_id(),
                )
            except InvalidRecoveryCodeError as exc:
                form.add_error("code", str(exc))
            except PasswordPolicyError as exc:
                form.add_error("password", ValidationError(list(exc.messages)))
            else:
                messages.success(request, RECOVERY_COMPLETED_MESSAGE)
                target = login_url()
                if _is_htmx(request):
                    return _htmx_redirect(target)
                return _no_store(redirect(target))
    else:
        form = RecoveryForm()
    context: dict[str, Any] = {"form": form}
    return _render_auth(
        request,
        "accounts/recovery.html",
        "accounts/partials/_recovery_form.html",
        context,
    )


__all__ = [
    "login_view",
    "logout_view",
    "recovery_view",
    "refresh_view",
    "register_view",
]
