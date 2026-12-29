from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.forms import BaseForm
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils.cache import patch_vary_headers
from django.views.decorators.http import require_GET, require_http_methods

from web.forms import RecoveryReferenceForm, ReferenceForm

DEMO_ITEMS: tuple[str, ...] = (
    "Основы алгоритмов и структур данных",
    "Введение в дискретную математику",
    "Сборник задач по теории вероятностей",
    "Практикум по проектированию отказоустойчивых распределённых систем и обработке "
    "больших наборов данных для студенческих проектов",
)


@dataclass(frozen=True)
class PanelState:
    q: str
    error: bool
    empty: bool
    items: list[str]
    autofocus: bool = False


def _is_htmx(request: HttpRequest) -> bool:
    return bool(getattr(request, "htmx", False))


def _panel_state(q: str, *, autofocus: bool) -> PanelState:
    clean_q = q.strip()
    if clean_q.lower() == "error":
        return PanelState(q=clean_q, error=True, empty=False, items=[], autofocus=autofocus)
    if clean_q.lower() == "empty":
        return PanelState(q=clean_q, error=False, empty=True, items=[], autofocus=autofocus)
    if not clean_q:
        items = list(DEMO_ITEMS[:3])
    else:
        needle = clean_q.lower()
        items = [item for item in DEMO_ITEMS if needle in item.lower()]
    return PanelState(
        q=clean_q,
        error=False,
        empty=len(items) == 0,
        items=items,
        autofocus=autofocus,
    )


def _with_panel_context(context: dict[str, Any], q: str, *, autofocus: bool) -> dict[str, Any]:
    state = _panel_state(q, autofocus=autofocus)
    return {
        **context,
        "panel_q": state.q,
        "panel_error": state.error,
        "panel_empty": state.empty,
        "panel_items": state.items,
        "panel_autofocus": state.autofocus,
    }


def _render_with_vary(
    request: HttpRequest,
    full_template: str,
    partial_template: str,
    context: dict[str, Any],
) -> HttpResponse:
    template_name = partial_template if _is_htmx(request) else full_template
    response = render(request, template_name, context)
    patch_vary_headers(response, ["HX-Request"])
    return response


@require_http_methods(["GET", "POST"])
def reference_form_view(request: HttpRequest) -> HttpResponse:
    submitted = False
    if request.method == "POST":
        form: BaseForm = ReferenceForm(request.POST)
        if form.is_valid():
            submitted = True
            form = ReferenceForm()
    else:
        form = ReferenceForm()
    context: dict[str, Any] = {
        "form": form,
        "submitted": submitted,
        **_with_panel_context({}, "", autofocus=False),
    }
    return _render_with_vary(
        request,
        "web/reference_form.html",
        "web/partials/_reference_form.html",
        context,
    )


@require_GET
def reference_panel_view(request: HttpRequest) -> HttpResponse:
    q = str(request.GET.get("q", ""))
    autofocus = _is_htmx(request)
    context: dict[str, Any] = _with_panel_context({}, q, autofocus=autofocus)
    return _render_with_vary(
        request,
        "web/reference_panel.html",
        "web/partials/_reference_panel.html",
        context,
    )


@require_http_methods(["GET", "POST"])
def recovery_reference_view(request: HttpRequest) -> HttpResponse:
    submitted = False
    if request.method == "POST":
        form: BaseForm = RecoveryReferenceForm(request.POST)
        if form.is_valid():
            submitted = True
            form = RecoveryReferenceForm()
    else:
        form = RecoveryReferenceForm()
    context: dict[str, Any] = {"form": form, "submitted": submitted}
    return _render_with_vary(
        request,
        "web/reference_recovery.html",
        "web/partials/_reference_recovery_form.html",
        context,
    )


@require_GET
def privacy_policy_view(request: HttpRequest) -> HttpResponse:
    return render(request, "web/privacy.html")


def error_403(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    del exception
    return render(request, "403.html", status=403)


def error_404(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    del exception
    return render(request, "404.html", status=404)


def error_500(request: HttpRequest) -> HttpResponse:
    return render(request, "500.html", status=500)


def service_unavailable(request: HttpRequest) -> HttpResponse:
    return render(request, "503.html", status=503)
