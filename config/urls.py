from django.contrib import admin
from django.urls import include, path

from config.views import healthz, readyz

handler403 = "web.views.error_403"
handler404 = "web.views.error_404"
handler500 = "web.views.error_500"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("healthz", healthz, name="healthz"),
    path("readyz", readyz, name="readyz"),
    path("catalog/", include("web.catalog_urls")),
    path("", include("web.urls")),
]
