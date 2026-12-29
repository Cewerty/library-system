from __future__ import annotations

from django.urls import include, path

app_name = "web"

urlpatterns = [
    path("", include("accounts.urls")),
    path("", include("web.account_urls")),
]
