from django.urls import include, path
from django.views.generic import RedirectView

from web import views

app_name = "web"

urlpatterns = [
    path("", RedirectView.as_view(url="/catalog/", permanent=False), name="home"),
    path("privacy/", views.privacy_policy_view, name="privacy"),
    path("", include("accounts.urls")),
    path("", include("web.account_urls")),
    path("ui/reference/", views.reference_form_view, name="ui_reference"),
    path("ui/reference/panel/", views.reference_panel_view, name="ui_reference_panel"),
    path("ui/reference/recovery/", views.recovery_reference_view, name="ui_reference_recovery"),
]
