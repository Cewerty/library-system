from __future__ import annotations

from django.contrib import admin
from django.urls import include, path

from tests.feat01 import probe_views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("tests.feat01.web_urls_test")),
    path("probe/login/", probe_views.login_probe_view, name="staff_probe_login"),
    path(
        "probe/librarian/",
        probe_views.librarian_probe_view,
        name="staff_probe_librarian",
    ),
]
