from __future__ import annotations

from django.contrib import admin
from django.urls import include, path

from tests.feat01 import probe_views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("accounts.urls")),
    path("", include("web.account_urls")),
    path("", include("web.urls")),
    path("probe/csrf/", probe_views.csrf_probe_view, name="csrf_probe"),
    path("probe/login/", probe_views.login_probe_view, name="login_probe"),
    path("probe/librarian/", probe_views.librarian_probe_view, name="librarian_probe"),
]
