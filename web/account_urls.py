from __future__ import annotations

from django.urls import path

from web import account_views

app_name = "account"

urlpatterns = [
    path("account/", account_views.account_dashboard_view, name="dashboard"),
    path("account/loans/", account_views.account_loans_view, name="loans"),
]
